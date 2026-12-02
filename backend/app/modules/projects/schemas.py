"""项目模块 Pydantic 2.x 请求与响应契约。"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ProjectRole = Literal["owner", "tester", "viewer"]
CredentialKind = Literal["api_key", "bearer_token", "basic_auth", "ssh_key", "webhook_secret", "other"]


class ProjectCreateRequest(BaseModel):
    organization_id: int
    name: str = Field(..., min_length=2, max_length=120)
    key: str = Field(..., min_length=2, max_length=40, pattern=r"^[A-Z0-9_-]+$")
    description: str = Field(default="", max_length=1000)


class ProjectUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=1000)


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    name: str
    key: str
    description: str
    my_role: str | None = None
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ProjectMemberAddRequest(BaseModel):
    user_id: int
    role: ProjectRole = "tester"


class ProjectMemberUpdateRequest(BaseModel):
    role: ProjectRole


class ProjectMemberOut(BaseModel):
    id: int
    project_id: int
    user_id: int
    username: str
    email: str
    full_name: str
    role: str
    created_at: datetime


class EnvironmentCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    base_url: str = Field(default="", max_length=500)
    headers: dict[str, str] = Field(default_factory=dict)
    variables: dict[str, str] = Field(default_factory=dict)
    is_default: bool = False
    is_production: bool = False


class EnvironmentUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    base_url: str | None = Field(default=None, max_length=500)
    headers: dict[str, str] | None = None
    variables: dict[str, str] | None = None
    is_default: bool | None = None
    is_production: bool | None = None


class EnvironmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    base_url: str
    headers: dict[str, str]
    variables: dict[str, str]
    is_default: bool
    is_production: bool
    created_at: datetime
    updated_at: datetime


class CredentialCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    kind: CredentialKind = "api_key"
    secret_value: str = Field(..., min_length=1, max_length=4096)
    description: str = Field(default="", max_length=500)


class CredentialUpdateRequest(BaseModel):
    kind: CredentialKind | None = None
    secret_value: str | None = Field(default=None, min_length=1, max_length=4096)
    description: str | None = Field(default=None, max_length=500)


class CredentialOut(BaseModel):
    """凭据响应契约：严禁包含 encrypted_value 或明文 secret_value。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    kind: str
    masked_value: str
    description: str
    created_at: datetime
    updated_at: datetime


class AuthorizedTargetCreateRequest(BaseModel):
    scheme: Literal["http", "https"] = "https"
    host: str = Field(..., min_length=1, max_length=255)
    port: int = Field(default=443, ge=1, le=65535)
    allow_active_scan: bool = False
    note: str = Field(default="", max_length=255)


class AuthorizedTargetUpdateRequest(BaseModel):
    """授权出站目标局部更新请求（避免删除重建级联误删安全扫描配置）。"""

    scheme: Literal["http", "https"] | None = None
    host: str | None = Field(default=None, min_length=1, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    allow_active_scan: bool | None = None
    note: str | None = Field(default=None, max_length=255)


class AuthorizedTargetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    scheme: str
    host: str
    port: int
    allow_active_scan: bool
    note: str
    created_at: datetime
