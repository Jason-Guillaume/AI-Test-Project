"""接口管理、统一调试与 OpenAPI 契约测试 REST API 路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.api_testing.contract_runner import run_contract_tests
from app.modules.api_testing.models import ApiDefinition
from app.modules.api_testing.schemas import (
    ApiBatchDeleteRequest,
    ApiBatchMoveRequest,
    ApiBatchOutcome,
    ApiCollectionCreate,
    ApiCollectionOut,
    ApiCollectionTreeNode,
    ApiCollectionUpdate,
    ApiDebugHistoryOut,
    ApiDebugRequest,
    ApiDebugResponse,
    ApiDefinitionCreate,
    ApiDefinitionOut,
    ApiDefinitionUpdate,
    ApiHistoryOut,
    ApiImportPreviewResult,
    ApiImportRequest,
    ApiImportResult,
    ApiLinkedTestCaseOut,
    ContractTestRequest,
    ContractTestResponse,
)
from app.modules.api_testing.service import ApiTestingService, export_to_curl

router = APIRouter(tags=["api_testing"])


@router.get("/projects/{project_id}/api-collections", response_model=list[ApiCollectionOut])
def list_collections(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[ApiCollectionOut]:
    return ApiTestingService.list_collections(db, auth, project_id)


@router.get("/projects/{project_id}/api-collections/tree", response_model=list[ApiCollectionTreeNode])
def get_collection_tree(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[ApiCollectionTreeNode]:
    return ApiTestingService.get_collection_tree(db, auth, project_id)


@router.post("/projects/{project_id}/api-collections", response_model=ApiCollectionOut, status_code=status.HTTP_201_CREATED)
def create_collection(
    project_id: int,
    body: ApiCollectionCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApiCollectionOut:
    return ApiTestingService.create_collection(db, auth, project_id, body)


@router.patch("/projects/{project_id}/api-collections/{collection_id}", response_model=ApiCollectionOut)
def update_collection(
    project_id: int,
    collection_id: int,
    body: ApiCollectionUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApiCollectionOut:
    return ApiTestingService.update_collection(db, auth, project_id, collection_id, body)


@router.delete("/projects/{project_id}/api-collections/{collection_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_collection(
    project_id: int,
    collection_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> None:
    ApiTestingService.delete_collection(db, auth, project_id, collection_id)


@router.get("/projects/{project_id}/apis", response_model=PaginatedResponse[ApiDefinitionOut])
def list_apis(
    project_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    collection_id: int | None = Query(default=None),
    uncategorized: bool = Query(default=False),
    method: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    tag: str | None = Query(default=None),
    sort_by: str = Query(default="id"),
    sort_order: str = Query(default="desc"),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[ApiDefinitionOut]:
    return ApiTestingService.list_definitions(
        db,
        auth,
        project_id,
        page=page,
        page_size=page_size,
        collection_id=collection_id,
        uncategorized=uncategorized,
        method=method,
        keyword=keyword,
        tag=tag,
        sort_by=sort_by,
        sort_order=sort_order,
    )


@router.post("/projects/{project_id}/apis/batch-move", response_model=ApiBatchOutcome)
def batch_move_apis(
    project_id: int,
    body: ApiBatchMoveRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApiBatchOutcome:
    return ApiTestingService.batch_move_definitions(db, auth, project_id, body)


@router.post("/projects/{project_id}/apis/batch-delete", response_model=ApiBatchOutcome)
def batch_delete_apis(
    project_id: int,
    body: ApiBatchDeleteRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApiBatchOutcome:
    return ApiTestingService.batch_delete_definitions(db, auth, project_id, body)


@router.post("/projects/{project_id}/apis", response_model=ApiDefinitionOut, status_code=status.HTTP_201_CREATED)
def create_api(
    project_id: int,
    body: ApiDefinitionCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApiDefinitionOut:
    return ApiTestingService.create_definition(db, auth, project_id, body)


@router.get("/projects/{project_id}/apis/export")
def export_apis(
    project_id: int,
    collection_id: int | None = Query(default=None),
    uncategorized: bool = Query(default=False),
    api_ids: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> Response:
    parsed_ids = [int(x) for x in api_ids.split(",") if x.strip().isdigit()] if api_ids else None
    data, media_type, filename = ApiTestingService.export_definitions_openapi(
        db,
        auth,
        project_id,
        collection_id=collection_id,
        uncategorized=uncategorized,
        api_ids=parsed_ids,
    )
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/projects/{project_id}/apis/{api_id}", response_model=ApiDefinitionOut)
def get_api(
    project_id: int,
    api_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApiDefinitionOut:
    return ApiTestingService.get_definition(db, auth, project_id, api_id)


@router.patch("/projects/{project_id}/apis/{api_id}", response_model=ApiDefinitionOut)
def update_api(
    project_id: int,
    api_id: int,
    body: ApiDefinitionUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApiDefinitionOut:
    return ApiTestingService.update_definition(db, auth, project_id, api_id, body)


@router.delete("/projects/{project_id}/apis/{api_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_api(
    project_id: int,
    api_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> None:
    ApiTestingService.delete_definition(db, auth, project_id, api_id)


@router.post("/projects/{project_id}/apis/{api_id}/clone", response_model=ApiDefinitionOut, status_code=status.HTTP_201_CREATED)
def clone_api(
    project_id: int,
    api_id: int,
    target_collection_id: int | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApiDefinitionOut:
    return ApiTestingService.clone_definition(db, auth, project_id, api_id, target_collection_id=target_collection_id)


@router.get("/projects/{project_id}/apis/{api_id}/history", response_model=list[ApiHistoryOut])
def list_api_history(
    project_id: int,
    api_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[ApiHistoryOut]:
    return ApiTestingService.list_definition_history(db, auth, project_id, api_id)


@router.get("/projects/{project_id}/apis/{api_id}/test-cases", response_model=list[ApiLinkedTestCaseOut])
def list_api_linked_test_cases(
    project_id: int,
    api_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[ApiLinkedTestCaseOut]:
    return ApiTestingService.list_linked_test_cases(db, auth, project_id, api_id)


@router.post("/projects/{project_id}/apis/import/preview", response_model=ApiImportPreviewResult)
def preview_import_apis(
    project_id: int,
    body: ApiImportRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApiImportPreviewResult:
    return ApiTestingService.preview_import(db, auth, project_id, body)


@router.post("/projects/{project_id}/apis/import", response_model=ApiImportResult)
def import_apis(
    project_id: int,
    body: ApiImportRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApiImportResult:
    return ApiTestingService.import_definitions(db, auth, project_id, body)


@router.get("/projects/{project_id}/apis/{api_id}/export-curl")
def export_api_curl(
    project_id: int,
    api_id: int,
    base_url: str = Query(default=""),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    require_project_role(db, auth, project_id, min_role="viewer")
    api = db.scalar(
        select(ApiDefinition).where(
            ApiDefinition.id == api_id, ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None)
        )
    )
    if api is None:
        raise AppError(404, "API_NOT_FOUND", "接口定义不存在")
    return {"curl": export_to_curl(api, base_url=base_url)}


@router.post("/projects/{project_id}/apis/{api_id}/debug", response_model=ApiDebugResponse)
def debug_api(
    project_id: int,
    api_id: int,
    body: ApiDebugRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApiDebugResponse:
    return ApiTestingService.debug_api(db, auth, project_id, api_id, body)


@router.get("/projects/{project_id}/api-debug-histories", response_model=list[ApiDebugHistoryOut])
def list_debug_histories(
    project_id: int,
    api_id: int | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[ApiDebugHistoryOut]:
    return ApiTestingService.list_debug_history(db, auth, project_id, api_id=api_id)


@router.post("/projects/{project_id}/apis/contract-test", response_model=ContractTestResponse)
def execute_contract_test(
    project_id: int,
    body: ContractTestRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ContractTestResponse:
    return run_contract_tests(db, auth, project_id, body)
