"""测试数据工厂 Pydantic Schema（模板、数据集、批量造数、导入导出、参数引用与前置/后置造数）。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ToolInvokeRequest(BaseModel):
    tool_name: str
    payload: dict[str, Any] = Field(default_factory=dict)


class DataTemplateCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    description: str = ""
    schema_spec: dict[str, Any] = Field(default_factory=dict)
    cleanup_config: dict[str, Any] = Field(default_factory=dict)


class DataTemplateUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = None
    schema_spec: dict[str, Any] | None = None
    cleanup_config: dict[str, Any] | None = None


class DataTemplateCloneRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)


class DataTemplateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    description: str
    schema_spec: dict[str, Any]
    cleanup_config: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class DataTemplatePreviewRequest(BaseModel):
    """数据模板预览请求（不落库数据池、不触发外部接口写入）。"""

    count: int = Field(default=3, ge=1, le=20)
    seed: int | None = None
    mode: Literal["normal", "boundary", "abnormal"] = "normal"
    schema_override: dict[str, Any] | None = None


class DataTemplateFieldSummary(BaseModel):
    """数据模板单字段规则摘要。"""

    field: str
    rule_type: str
    rule: Any


class DataTemplatePreviewOut(BaseModel):
    """数据模板预览样例与字段规则摘要响应。"""

    template_id: int
    template_name: str
    mode: str
    seed: int | None = None
    count: int
    field_rules: list[DataTemplateFieldSummary] = Field(default_factory=list)
    samples: list[dict[str, Any]] = Field(default_factory=list)


class DataPoolGenerateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    template_id: int | None = None
    environment_id: int | None = None
    count: int = Field(default=5, ge=1, le=200)
    seed: int | None = None
    mode: Literal["normal", "boundary", "abnormal"] = "normal"
    schema_override: dict[str, Any] | None = None
    provision_via_api: dict[str, Any] | None = None  # {"method": "POST", "url": "...", "extract_id_jsonpath": "$.id"}


class DataPoolImportRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    environment_id: int | None = None
    format: Literal["json", "csv", "excel"] = "json"
    content: str = Field(..., min_length=1)
    is_base64: bool = False


class DataPoolOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    environment_id: int | None = None
    template_id: int | None = None
    name: str
    records_json: list[dict[str, Any]]
    status: str
    cleaned_at: datetime | None = None
    created_at: datetime


class DataReferenceResolveRequest(BaseModel):
    payload: Any


class DataHistoryOut(BaseModel):
    id: int
    action: str
    actor_username: str
    summary: str
    detail: dict[str, Any] | None = None
    created_at: datetime


class DataAssetBindingCreate(BaseModel):
    """绑定数据模板或数据池到测试用例或业务场景。"""

    asset_kind: Literal["template", "pool"]
    asset_id: int = Field(..., ge=1)
    target_type: Literal["test_case", "business_scenario"]
    target_id: int = Field(..., ge=1)
    param_alias: str = Field(default="", max_length=80)
    note: str = Field(default="", max_length=255)


class DataAssetBindingOut(BaseModel):
    id: int
    project_id: int
    asset_kind: str
    asset_id: int
    asset_name: str = ""
    target_type: str
    target_id: int
    target_title: str = ""
    param_alias: str = ""
    note: str = ""
    created_at: datetime
