"""系统模块 Pydantic 2.x 请求与响应契约。"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

OrgRole = Literal["owner", "admin", "member"]


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    email: str
    full_name: str
    is_active: bool
    is_admin: bool
    last_login_at: datetime | None = None
    created_at: datetime


class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9_.-]+$")
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=72)
    full_name: str = Field(default="", max_length=120)


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=120)
    password: str = Field(..., min_length=1, max_length=72)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: datetime
    user: UserOut


class ChangePasswordRequest(BaseModel):
    old_password: str = Field(..., min_length=1, max_length=72)
    new_password: str = Field(..., min_length=8, max_length=72)


class UserCreateRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9_.-]+$")
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=72)
    full_name: str = Field(default="", max_length=120)
    is_admin: bool = False


class UserUpdateRequest(BaseModel):
    full_name: str | None = Field(default=None, max_length=120)
    email: EmailStr | None = None
    is_active: bool | None = None
    is_admin: bool | None = None


class ResetPasswordRequest(BaseModel):
    new_password: str = Field(..., min_length=8, max_length=72)


class OrganizationCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    slug: str = Field(..., min_length=2, max_length=80, pattern=r"^[a-z0-9-]+$")
    description: str = Field(default="", max_length=1000)


class OrganizationUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=1000)


class OrganizationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    slug: str
    description: str
    my_role: str | None = None
    created_at: datetime
    updated_at: datetime


class OrgMemberAddRequest(BaseModel):
    user_id: int
    role: OrgRole = "member"


class OrgMemberUpdateRequest(BaseModel):
    role: OrgRole


class OrgMemberOut(BaseModel):
    id: int
    organization_id: int
    user_id: int
    username: str
    email: str
    full_name: str
    role: str
    created_at: datetime


class ApiTokenCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    expires_days: int | None = Field(default=90, ge=1, le=365)


class ApiTokenOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    token_prefix: str
    expires_at: datetime | None = None
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None
    created_at: datetime


class ApiTokenCreateResponse(ApiTokenOut):
    plain_token: str


class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    actor_user_id: int | None
    actor_username: str
    organization_id: int | None
    project_id: int | None
    action: str
    resource_type: str
    resource_id: str
    summary: str
    detail: dict | None = None
    request_id: str
    created_at: datetime


class DashboardOverviewOut(BaseModel):
    organization_count: int
    project_count: int
    active_user_count: int | None = None
    recent_audits: list[AuditLogOut]
