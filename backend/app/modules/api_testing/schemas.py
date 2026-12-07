"""接口管理、统一执行内核与契约测试 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

HttpMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
BodyType = Literal["none", "json", "form", "multipart", "raw"]


class ApiCollectionCreate(BaseModel):
    parent_id: int | None = None
    name: str = Field(..., min_length=1, max_length=120)
    description: str = ""
    variables: dict[str, str] = Field(default_factory=dict)


class ApiCollectionUpdate(BaseModel):
    parent_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None
    variables: dict[str, str] | None = None


class ApiCollectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    parent_id: int | None = None
    name: str
    description: str
    variables: dict[str, str]
    created_at: datetime


class ApiCollectionTreeNode(BaseModel):
    id: int
    project_id: int
    parent_id: int | None = None
    name: str
    description: str = ""
    direct_api_count: int = 0
    api_count: int = 0
    children: list[ApiCollectionTreeNode] = Field(default_factory=list)


class ApiBatchMoveRequest(BaseModel):
    api_ids: list[int] = Field(..., min_length=1)
    collection_id: int | None = None


class ApiBatchDeleteRequest(BaseModel):
    api_ids: list[int] = Field(..., min_length=1)


class ApiBatchOutcome(BaseModel):
    requested: int
    succeeded: int
    failed: int = 0
    errors: list[dict[str, Any]] = Field(default_factory=list)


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
    body_type: BodyType = "none"
    body_content: Any = None
    response_schema: dict[str, Any] | None = None
    tags: list[str] = Field(default_factory=list)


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
    body_type: BodyType | None = None
    body_content: Any = None
    response_schema: dict[str, Any] | None = None
    tags: list[str] | None = None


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
    tags: list[str] = Field(default_factory=list)
    definition_hash: str
    version: int
    source_type: str
    created_at: datetime
    updated_at: datetime


class ApiHistoryOut(BaseModel):
    id: int
    action: str
    actor_username: str
    summary: str
    detail: dict[str, Any] | None = None
    created_at: datetime


class ApiLinkedTestCaseOut(BaseModel):
    id: int
    suite_id: int | None = None
    title: str
    case_type: str
    priority: str
    review_status: str


class ApiImportRequest(BaseModel):
    source_type: Literal["openapi", "curl", "postman", "bruno"]
    content: str = Field(..., min_length=1)
    collection_id: int | None = None
    auto_create_collections: bool = True
    conflict_strategy: Literal["overwrite", "skip"] = "skip"
    tags: list[str] = Field(default_factory=list)
    preview_fingerprint: str | None = None


class ApiImportDiffItem(BaseModel):
    action: Literal["create", "update", "skip", "unchanged", "duplicate_in_batch", "error", "created", "updated", "skipped"]
    method: str
    path: str
    name: str = ""
    collection_path: str = ""
    existing_api_id: int | None = None
    existing_version: int | None = None
    version: int | None = None
    changed_fields: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    error: str | None = None


class ApiImportPreviewResult(BaseModel):
    total_parsed: int
    to_create: int
    to_update: int
    to_skip: int = 0
    unchanged: int
    duplicates_in_batch: int
    error_count: int = 0
    preview_fingerprint: str = ""
    collections_to_create: list[str] = Field(default_factory=list)
    diffs: list[ApiImportDiffItem] = Field(default_factory=list)
    errors: list[dict[str, Any]] = Field(default_factory=list)


class ApiImportResult(BaseModel):
    created: int
    updated: int
    unchanged: int
    skipped: int = 0
    failed: int = 0
    collections_created: int = 0
    created_collection_names: list[str] = Field(default_factory=list)
    diffs: list[dict[str, Any]] = Field(default_factory=list)
    errors: list[dict[str, Any]] = Field(default_factory=list)


class ApiAssertionRule(BaseModel):
    type: Literal[
        "status_code",
        "jsonpath",
        "field_equals",
        "contains",
        "json_schema",
        "header_equals",
        "header_contains",
        "response_time_ms",
    ]
    target: str = ""
    expected: Any = None


class ApiExtractRule(BaseModel):
    name: str
    source: Literal["jsonpath", "header", "status_code", "regex"] = "jsonpath"
    jsonpath: str = ""
    header: str = ""
    regex: str = ""


class UploadFileSpec(BaseModel):
    field_name: str = "file"
    filename: str = "upload.bin"
    content: str = ""
    content_base64: str | None = None
    content_type: str = "application/octet-stream"


class ApiDebugRequest(BaseModel):
    environment_id: int | None = None
    base_url_override: str | None = None
    variables: dict[str, Any] = Field(default_factory=dict)
    global_variables: dict[str, Any] = Field(default_factory=dict)
    headers_override: dict[str, str] = Field(default_factory=dict)
    query_override: dict[str, str] = Field(default_factory=dict)
    path_params_override: dict[str, str] = Field(default_factory=dict)
    cookies_override: dict[str, str] = Field(default_factory=dict)
    body_type_override: BodyType | None = None
    body_override: Any = None
    files: list[UploadFileSpec] = Field(default_factory=list)
    assertions: list[ApiAssertionRule] = Field(default_factory=list)
    extract_rules: list[ApiExtractRule] = Field(default_factory=list)
    timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)
    is_idempotent: bool = True
    max_retries: int = Field(default=0, ge=0, le=3)


class ApiDebugResponse(BaseModel):
    history_id: int
    method: str
    resolved_url: str
    response_status: int | None = None
    response_headers: dict[str, str] = Field(default_factory=dict)
    response_body: str = ""
    response_json: Any = None
    duration_ms: int
    attempts: int = 1
    assertions_passed: bool | None = None
    assertion_results: list[dict[str, Any]] = Field(default_factory=list)
    extracted_variables: dict[str, Any] = Field(default_factory=dict)
    execution_logs: list[dict[str, Any]] = Field(default_factory=list)
    error_code: str = ""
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


class ContractTestRequest(BaseModel):
    name: str = Field(default="OpenAPI 契约测试", min_length=1, max_length=200)
    environment_id: int | None = None
    base_url: str | None = None
    openapi_content: str | None = None
    operations_filter: list[str] = Field(default_factory=list)
    headers: dict[str, str] = Field(default_factory=dict)
    max_examples: int = Field(default=5, ge=1, le=50)
    include_negative: bool = True
    include_stateful: bool = False
    seed: int | None = None
    timeout_seconds: float = Field(default=15.0, ge=1.0, le=60.0)


class ContractCaseResult(BaseModel):
    operation: str
    generation_mode: str
    method: str
    path: str
    status_code: int | None = None
    passed: bool
    duration_ms: int
    failure_message: str = ""
    reproduce_curl: str = ""


class ContractTestResponse(BaseModel):
    run_id: int
    job_id: int
    report_id: int
    status: str
    seed: int
    total_cases: int
    passed_cases: int
    failed_cases: int
    stateful_links_detected: int = 0
    cases: list[ContractCaseResult] = Field(default_factory=list)
