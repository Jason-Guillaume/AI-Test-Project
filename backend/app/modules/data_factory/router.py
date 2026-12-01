"""数据工厂 REST API 路由。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.data_factory.service import DataFactoryService

router = APIRouter(tags=["data_factory"])


class ToolInvokeRequest(BaseModel):
    tool_name: str
    payload: dict[str, Any] = Field(default_factory=dict)


class DataTemplateCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    description: str = ""
    schema_spec: dict[str, str] = Field(default_factory=dict)
    cleanup_config: dict[str, Any] = Field(default_factory=dict)


class DataTemplateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    name: str
    description: str
    schema_spec: dict[str, Any]
    created_at: datetime


class DataPoolGenerateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    template_id: int | None = None
    environment_id: int | None = None
    count: int = Field(default=5, ge=1, le=200)
    schema_override: dict[str, str] | None = None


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


@router.post("/projects/{project_id}/data-factory/invoke")
def invoke_tool(project_id: int, body: ToolInvokeRequest, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.core.deps import require_project_role
    require_project_role(db, auth, project_id, min_role="viewer")
    return DataFactoryService.invoke_tool(body.tool_name, body.payload)


@router.get("/projects/{project_id}/data-templates", response_model=list[DataTemplateOut])
def list_templates(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[DataTemplateOut]:
    return [DataTemplateOut.model_validate(t) for t in DataFactoryService.list_templates(db, auth, project_id)]


@router.post("/projects/{project_id}/data-templates", response_model=DataTemplateOut, status_code=status.HTTP_201_CREATED)
def create_template(project_id: int, body: DataTemplateCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> DataTemplateOut:
    return DataTemplateOut.model_validate(
        DataFactoryService.create_template(
            db, auth, project_id, name=body.name, description=body.description, schema_spec=body.schema_spec, cleanup_config=body.cleanup_config
        )
    )


@router.get("/projects/{project_id}/data-pools", response_model=list[DataPoolOut])
def list_pools(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[DataPoolOut]:
    return [DataPoolOut.model_validate(p) for p in DataFactoryService.list_pools(db, auth, project_id)]


@router.post("/projects/{project_id}/data-pools/generate", response_model=DataPoolOut, status_code=status.HTTP_201_CREATED)
def generate_pool(project_id: int, body: DataPoolGenerateRequest, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> DataPoolOut:
    return DataPoolOut.model_validate(
        DataFactoryService.generate_pool(
            db,
            auth,
            project_id,
            name=body.name,
            template_id=body.template_id,
            environment_id=body.environment_id,
            count=body.count,
            schema_override=body.schema_override,
        )
    )


@router.post("/projects/{project_id}/data-pools/{pool_id}/cleanup", response_model=DataPoolOut)
def cleanup_pool(project_id: int, pool_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> DataPoolOut:
    return DataPoolOut.model_validate(DataFactoryService.cleanup_pool(db, auth, project_id, pool_id))
