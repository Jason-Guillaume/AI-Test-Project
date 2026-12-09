"""数据工厂 REST API 路由（模板、批量造数、导入导出、参数引用、历史与受控清理）。"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context, require_project_role
from app.modules.data_factory.schemas import (
    DataAssetBindingCreate,
    DataAssetBindingOut,
    DataHistoryOut,
    DataPoolGenerateRequest,
    DataPoolImportRequest,
    DataPoolOut,
    DataReferenceResolveRequest,
    DataTemplateCloneRequest,
    DataTemplateCreate,
    DataTemplateOut,
    DataTemplatePreviewOut,
    DataTemplatePreviewRequest,
    DataTemplateUpdate,
    ToolInvokeRequest,
)
from app.modules.data_factory.service import DataFactoryService

router = APIRouter(tags=["data_factory"])


@router.post("/projects/{project_id}/data-factory/invoke")
def invoke_tool(
    project_id: int,
    body: ToolInvokeRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_project_role(db, auth, project_id, min_role="viewer")
    return DataFactoryService.invoke_tool(body.tool_name, body.payload)


@router.get("/projects/{project_id}/data-templates", response_model=list[DataTemplateOut])
def list_templates(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[DataTemplateOut]:
    return [DataTemplateOut.model_validate(t) for t in DataFactoryService.list_templates(db, auth, project_id)]


@router.post("/projects/{project_id}/data-templates", response_model=DataTemplateOut, status_code=status.HTTP_201_CREATED)
def create_template(
    project_id: int,
    body: DataTemplateCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DataTemplateOut:
    return DataTemplateOut.model_validate(
        DataFactoryService.create_template(
            db,
            auth,
            project_id,
            name=body.name,
            description=body.description,
            schema_spec=body.schema_spec,
            cleanup_config=body.cleanup_config,
        )
    )


@router.patch("/projects/{project_id}/data-templates/{template_id}", response_model=DataTemplateOut)
def update_template(
    project_id: int,
    template_id: int,
    body: DataTemplateUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DataTemplateOut:
    return DataTemplateOut.model_validate(
        DataFactoryService.update_template(db, auth, project_id, template_id, body.model_dump(exclude_unset=True))
    )


@router.delete("/projects/{project_id}/data-templates/{template_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_template(
    project_id: int,
    template_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> None:
    DataFactoryService.delete_template(db, auth, project_id, template_id)


@router.post("/projects/{project_id}/data-templates/{template_id}/clone", response_model=DataTemplateOut, status_code=status.HTTP_201_CREATED)
def clone_template(
    project_id: int,
    template_id: int,
    body: DataTemplateCloneRequest | None = Body(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DataTemplateOut:
    return DataTemplateOut.model_validate(
        DataFactoryService.clone_template(db, auth, project_id, template_id, new_name=body.name if body else None)
    )


@router.post("/projects/{project_id}/data-templates/{template_id}/preview", response_model=DataTemplatePreviewOut)
def preview_template(
    project_id: int,
    template_id: int,
    body: DataTemplatePreviewRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DataTemplatePreviewOut:
    return DataFactoryService.preview_template(
        db,
        auth,
        project_id,
        template_id,
        count=body.count,
        seed=body.seed,
        mode=body.mode,
        schema_override=body.schema_override,
    )


@router.get("/projects/{project_id}/data-pools", response_model=list[DataPoolOut])
def list_pools(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[DataPoolOut]:
    return [DataPoolOut.model_validate(p) for p in DataFactoryService.list_pools(db, auth, project_id)]


@router.post("/projects/{project_id}/data-pools/generate", response_model=DataPoolOut, status_code=status.HTTP_201_CREATED)
def generate_pool(
    project_id: int,
    body: DataPoolGenerateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DataPoolOut:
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
            seed=body.seed,
            mode=body.mode,
            provision_via_api=body.provision_via_api,
        )
    )


@router.post("/projects/{project_id}/data-pools/import", response_model=DataPoolOut, status_code=status.HTTP_201_CREATED)
def import_pool(
    project_id: int,
    body: DataPoolImportRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DataPoolOut:
    return DataPoolOut.model_validate(
        DataFactoryService.import_pool(
            db,
            auth,
            project_id,
            name=body.name,
            environment_id=body.environment_id,
            fmt=body.format,
            content=body.content,
            is_base64=body.is_base64,
        )
    )


@router.get("/projects/{project_id}/data-pools/{pool_id}/export")
def export_pool(
    project_id: int,
    pool_id: int,
    fmt: Literal["json", "csv", "excel"] = Query(default="json", alias="format"),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> Response:
    content_bytes, media_type, ext = DataFactoryService.export_pool(db, auth, project_id, pool_id, fmt)
    return Response(
        content=content_bytes,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="dataset_{pool_id}.{ext}"'},
    )


@router.post("/projects/{project_id}/data-pools/{pool_id}/cleanup", response_model=DataPoolOut)
def cleanup_pool(
    project_id: int,
    pool_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DataPoolOut:
    return DataPoolOut.model_validate(DataFactoryService.cleanup_pool(db, auth, project_id, pool_id))


@router.post("/projects/{project_id}/data-factory/resolve-references")
def resolve_dataset_references(
    project_id: int,
    body: DataReferenceResolveRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return {"resolved": DataFactoryService.resolve_dataset_references(db, auth, project_id, body.payload)}


@router.get("/projects/{project_id}/data-factory/history", response_model=list[DataHistoryOut])
def list_data_factory_history(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[DataHistoryOut]:
    return DataFactoryService.list_history(db, auth, project_id)


@router.get("/projects/{project_id}/data-factory/bindings", response_model=list[DataAssetBindingOut])
def list_data_asset_bindings(
    project_id: int,
    asset_kind: Literal["template", "pool"] | None = Query(default=None),
    asset_id: int | None = Query(default=None),
    target_type: Literal["test_case", "business_scenario"] | None = Query(default=None),
    target_id: int | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[DataAssetBindingOut]:
    return DataFactoryService.list_bindings(
        db, auth, project_id, asset_kind=asset_kind, asset_id=asset_id, target_type=target_type, target_id=target_id
    )


@router.post("/projects/{project_id}/data-factory/bindings", response_model=DataAssetBindingOut, status_code=status.HTTP_201_CREATED)
def create_data_asset_binding(
    project_id: int,
    body: DataAssetBindingCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DataAssetBindingOut:
    return DataFactoryService.create_binding(db, auth, project_id, body)


@router.delete("/projects/{project_id}/data-factory/bindings/{binding_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_data_asset_binding(
    project_id: int,
    binding_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> Response:
    DataFactoryService.delete_binding(db, auth, project_id, binding_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
