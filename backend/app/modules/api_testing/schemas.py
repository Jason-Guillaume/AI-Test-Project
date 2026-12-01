"""接口管理与 API 自动化 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

HttpMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]


class ApiCollectionCreate(BaseModel):
    parent_id: int | None = None
    name: str = Field(..., min_length=1, max_length=120)
    description: str = ""
    variables: dict[str, str] = Field(default_factory=dict)


class ApiCollectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    parent_id: int | None = None
    name: str
    description: str
    variables: dict[str, str]
    created_at: datetime


class ApiDefinitionCreate(BaseModel):
    collection_id: int | None = None
    name: str = Field(..., min_length=1, max_length=200)
    method: HttpMethod = "GET"
    path: str = Field(..., min_length=1, max_length=500)
    description: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    query_params: dict[str, str] = Field(default_factory=dict)
    path_params: dict[str, str] = Field(default_factory=dict)
    cookies: dict[str, str] = Field(default_factory=dict)
    auth_config: dict[str, Any] = Field(default_factory=dict)
    body_type: Literal["none", "json", "form", "multipart", "raw"] = "none"
    body_content: Any = None
    response_schema: dict[str, Any] | None = None


class ApiDefinitionUpdate(BaseModel):
    collection_id: int | None = None
    name: str | None = None
    method: HttpMethod | None = None
    path: str | None = None
    description: str | None = None
    headers: dict[str, str] | None = None
    query_params: dict[str, str] | None = None
    path_params: dict[str, str] | None = None
    cookies: dict[str, str] | None = None
    auth_config: dict[str, Any] | None = None
    body_type: Literal["none", "json", "form", "multipart", "raw"] | None = None
    body_content: Any = None
    response_schema: dict[str, Any] | None = None


class ApiDefinitionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    collection_id: int | None = None
    name: str
    method: str
    path: str
    description: str
    headers: dict[str, Any]
    query_params: dict[str, Any]
    path_params: dict[str, Any]
    cookies: dict[str, Any]
    auth_config: dict[str, Any]
    body_type: str
    body_content: Any = None
    response_schema: dict[str, Any] | None = None
    definition_hash: str
    version: int
    source_type: str
    created_at: datetime
    updated_at: datetime


class ApiImportRequest(BaseModel):
    source_type: Literal["openapi", "curl", "postman", "bruno"]
    content: str = Field(..., min_length=1)
    collection_id: int | None = None


class ApiImportResult(BaseModel):
    created: int
    updated: int
    unchanged: int
    diffs: list[dict[str, Any]] = Field(default_factory=list)


class ApiDebugRequest(BaseModel):
    environment_id: int | None = None
    base_url_override: str | None = None
    variables: dict[str, Any] = Field(default_factory=dict)
    headers_override: dict[str, str] = Field(default_factory=dict)
    query_override: dict[str, str] = Field(default_factory=dict)
    body_override: Any = None
    timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)


class ApiDebugResponse(BaseModel):
    history_id: int
    method: str
    resolved_url: str
    response_status: int | None = None
    response_headers: dict[str, str] = Field(default_factory=dict)
    response_body: str = ""
    response_json: Any = None
    duration_ms: int
    error_message: str = ""


class ApiDebugHistoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    api_id: int | None = None
    method: str
    resolved_url: str
    response_status: int | None = None
    duration_ms: int
    error_message: str
    created_at: datetime


class ApiAssertionRule(BaseModel):
    type: Literal["status_code", "jsonpath", "field_equals", "contains", "json_schema"]
    target: str = ""
    expected: Any = None


class ApiExtractRule(BaseModel):
    name: str
    jsonpath: str
