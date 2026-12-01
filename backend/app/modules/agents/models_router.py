"""模型供应商与模型管理中心 REST API 子路由。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.agents.model_center import ModelCenterService
from app.modules.agents.schemas import (
    ModelConfigCreate,
    ModelConfigOut,
    ModelConfigUpdate,
    ModelProviderCreate,
    ModelProviderOut,
    ModelProviderUpdate,
)

models_router = APIRouter()


@models_router.get("/organizations/{organization_id}/model-providers", response_model=list[ModelProviderOut])
def list_model_providers(
    organization_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[ModelProviderOut]:
    return [ModelProviderOut.model_validate(p) for p in ModelCenterService.list_providers(db, auth, organization_id)]


@models_router.post(
    "/organizations/{organization_id}/model-providers",
    response_model=ModelProviderOut,
    status_code=status.HTTP_201_CREATED,
)
def create_model_provider(
    organization_id: int,
    body: ModelProviderCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ModelProviderOut:
    return ModelProviderOut.model_validate(
        ModelCenterService.create_provider(db, auth, organization_id, body.model_dump())
    )


@models_router.patch("/organizations/{organization_id}/model-providers/{provider_id}", response_model=ModelProviderOut)
def update_model_provider(
    organization_id: int,
    provider_id: int,
    body: ModelProviderUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ModelProviderOut:
    return ModelProviderOut.model_validate(
        ModelCenterService.update_provider(db, auth, organization_id, provider_id, body.model_dump(exclude_unset=True))
    )


@models_router.post("/organizations/{organization_id}/model-providers/{provider_id}/discover")
def discover_provider_models(
    organization_id: int,
    provider_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return ModelCenterService.discover_provider_models(db, auth, organization_id, provider_id)


@models_router.get("/organizations/{organization_id}/models", response_model=list[ModelConfigOut])
def list_models(
    organization_id: int,
    model_kind: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[ModelConfigOut]:
    return [
        ModelConfigOut.model_validate(m)
        for m in ModelCenterService.list_models(db, auth, organization_id, model_kind=model_kind)
    ]


@models_router.post(
    "/organizations/{organization_id}/models", response_model=ModelConfigOut, status_code=status.HTTP_201_CREATED
)
def create_model(
    organization_id: int,
    body: ModelConfigCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ModelConfigOut:
    return ModelConfigOut.model_validate(ModelCenterService.create_model(db, auth, organization_id, body.model_dump()))


@models_router.patch("/organizations/{organization_id}/models/{model_id}", response_model=ModelConfigOut)
def update_model(
    organization_id: int,
    model_id: int,
    body: ModelConfigUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ModelConfigOut:
    return ModelConfigOut.model_validate(
        ModelCenterService.update_model(db, auth, organization_id, model_id, body.model_dump(exclude_unset=True))
    )


@models_router.post("/organizations/{organization_id}/models/{model_id}/toggle", response_model=ModelConfigOut)
def toggle_model(
    organization_id: int,
    model_id: int,
    is_active: bool = Query(...),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ModelConfigOut:
    return ModelConfigOut.model_validate(
        ModelCenterService.toggle_model(db, auth, organization_id, model_id, is_active=is_active)
    )


@models_router.post("/organizations/{organization_id}/models/{model_id}/test")
def test_model(
    organization_id: int,
    model_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return ModelCenterService.test_model_connectivity(db, auth, organization_id, model_id)
