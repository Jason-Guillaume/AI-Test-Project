"""测试用例管理、版本回滚、复制、批量操作与多格式导入导出路由。"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.test_management.routers.api_matching import router as api_matching_router
from app.modules.test_management.schemas.cases import (
    ExportCountOut,
    ImportConfirmOut,
    ImportPreviewOut,
    TestCaseBatchDelete,
    TestCaseBatchUpdate,
    TestCaseCloneRequest,
    TestCaseCreate,
    TestCaseDiffOut,
    TestCaseOut,
    TestCaseReviewRequest,
    TestCaseRevisionOut,
    TestCaseUpdate,
)
from app.modules.test_management.services.case_service import CaseService
from app.modules.test_management.services.import_export_service import ImportExportService
from app.modules.test_management.services.import_sheet_mapper import (
    parse_sheet_field_mappings_json,
    parse_sheet_header_rows_json,
    parse_sheet_names_json,
)

router = APIRouter(tags=["test_management"])
router.include_router(api_matching_router)


def _parse_mapping_json(raw: str | None) -> dict[str, str] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AppError(400, "INVALID_FIELD_MAPPING", f"field_mapping 不是合法 JSON：{exc}") from exc
    if not isinstance(parsed, dict):
        raise AppError(400, "INVALID_FIELD_MAPPING", "field_mapping 必须是 JSON 对象")
    return {str(k): str(v) for k, v in parsed.items()}


@router.get("/projects/{project_id}/test-cases", response_model=PaginatedResponse[TestCaseOut])
def list_cases(
    project_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    suite_id: int | None = Query(default=None),
    requirement_id: int | None = Query(default=None),
    scope_id: int | None = Query(default=None),
    test_point_id: int | None = Query(default=None),
    api_definition_id: int | None = Query(default=None),
    case_type: str | None = Query(default=None),
    category: str | None = Query(default=None),
    priority: str | None = Query(default=None),
    review_status: str | None = Query(default=None),
    tag: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    include_archived: bool = Query(default=False),
    archived_only: bool = Query(default=False),
    include_descendants: bool = Query(default=True),
    sort_by: str = Query(default="sort_order"),
    sort_order: str = Query(default="asc"),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[TestCaseOut]:
    return CaseService.list_cases(
        db,
        auth,
        project_id,
        page=page,
        page_size=page_size,
        suite_id=suite_id,
        requirement_id=requirement_id,
        scope_id=scope_id,
        test_point_id=test_point_id,
        api_definition_id=api_definition_id,
        case_type=case_type,
        category=category,
        priority=priority,
        review_status=review_status,
        tag=tag,
        keyword=keyword,
        include_archived=include_archived,
        archived_only=archived_only,
        include_descendants=include_descendants,
        sort_by=sort_by,
        sort_order=sort_order,
    )


@router.post("/projects/{project_id}/test-cases", response_model=TestCaseOut, status_code=status.HTTP_201_CREATED)
def create_case(
    project_id: int,
    body: TestCaseCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestCaseOut:
    return CaseService.create_case(db, auth, project_id, body)


def _parse_int_csv(raw: str | None) -> list[int] | None:
    if not raw:
        return None
    ids = [int(x) for x in raw.split(",") if x.strip().isdigit()]
    return ids or None


@router.get("/projects/{project_id}/test-cases/export/count", response_model=ExportCountOut)
def count_export_cases(
    project_id: int,
    scope: str | None = Query(default=None),
    case_ids: str | None = Query(default=None),
    suite_id: int | None = Query(default=None),
    include_descendants: bool = Query(default=True),
    keyword: str | None = Query(default=None),
    case_type: str | None = Query(default=None),
    priority: str | None = Query(default=None),
    review_status: str | None = Query(default=None),
    requirement_id: int | None = Query(default=None),
    api_definition_id: int | None = Query(default=None),
    category: str | None = Query(default=None),
    include_archived: bool = Query(default=False),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ExportCountOut:
    count = ImportExportService.count_export_cases(
        db, auth, project_id, scope=scope,
        case_ids=_parse_int_csv(case_ids), suite_id=suite_id, include_descendants=include_descendants,
        keyword=keyword, case_type=case_type, priority=priority, review_status=review_status,
        requirement_id=requirement_id, api_definition_id=api_definition_id, category=category,
        include_archived=include_archived,
    )
    return ExportCountOut(count=count)


@router.get("/projects/{project_id}/test-cases/export")
def export_cases(
    project_id: int,
    file_format: str = Query("xlsx", alias="format"),
    scope: str | None = Query(default=None),
    case_ids: str | None = Query(default=None),
    suite_id: int | None = Query(default=None),
    include_descendants: bool = Query(default=True),
    keyword: str | None = Query(default=None),
    case_type: str | None = Query(default=None),
    priority: str | None = Query(default=None),
    review_status: str | None = Query(default=None),
    requirement_id: int | None = Query(default=None),
    api_definition_id: int | None = Query(default=None),
    category: str | None = Query(default=None),
    include_archived: bool = Query(default=False),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> Response:
    data, media_type, filename = ImportExportService.export_cases(
        db, auth, project_id, file_format=file_format, scope=scope,
        case_ids=_parse_int_csv(case_ids), suite_id=suite_id, include_descendants=include_descendants,
        keyword=keyword, case_type=case_type, priority=priority, review_status=review_status,
        requirement_id=requirement_id, api_definition_id=api_definition_id, category=category,
        include_archived=include_archived,
    )
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/projects/{project_id}/test-cases/import/template")
def download_case_import_template(
    project_id: int,
    file_format: str = Query("xlsx", alias="format"),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> Response:
    data, media_type, filename = ImportExportService.download_template(db, auth, project_id, file_format=file_format)
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/projects/{project_id}/test-cases/export-excel")
def export_cases_excel(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> Response:
    data, media_type, filename = ImportExportService.export_cases(db, auth, project_id, file_format="xlsx")
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.post("/projects/{project_id}/test-cases/import-excel")
async def import_cases_excel(
    project_id: int,
    file: UploadFile = File(...),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    payload = await file.read()
    filename = file.filename or "import.xlsx"
    # 旧入口严格遵循预览摘要契约，禁止绕过批量导入确认门禁
    preview = ImportExportService.preview_import(
        db,
        auth,
        project_id,
        filename=filename,
        payload=payload,
        file_format="xlsx",
        duplicate_strategy="create_new",
    )
    res = ImportExportService.confirm_import(
        db,
        auth,
        project_id,
        filename=filename,
        payload=payload,
        file_format="xlsx",
        duplicate_strategy="create_new",
        partial_success=True,
        preview_digest=preview.preview_digest,
    )
    return {"imported": res.created}


@router.post("/projects/{project_id}/test-cases/import/preview", response_model=ImportPreviewOut)
async def preview_import_cases(
    project_id: int,
    file: UploadFile = File(...),
    file_format: str | None = Form(default=None),
    field_mapping: str | None = Form(default=None),
    sheet_name: str | None = Form(default=None),
    sheet_names: str | None = Form(default=None),
    header_row: int | None = Form(default=None, ge=1, le=50),
    sheet_header_rows: str | None = Form(default=None),
    sheet_field_mappings: str | None = Form(default=None),
    use_sheet_as_suite: bool = Form(default=True),
    default_case_type: str = Form(default="manual"),
    auto_bind_api: bool = Form(default=False),
    duplicate_strategy: str = Form(default="skip"),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ImportPreviewOut:
    return ImportExportService.preview_import(
        db, auth, project_id, filename=file.filename or "cases.csv", payload=await file.read(),
        file_format=file_format, field_mapping=_parse_mapping_json(field_mapping), sheet_name=sheet_name,
        sheet_names=parse_sheet_names_json(sheet_names), header_row=header_row,
        sheet_header_rows=parse_sheet_header_rows_json(sheet_header_rows),
        sheet_field_mappings=parse_sheet_field_mappings_json(sheet_field_mappings),
        use_sheet_as_suite=use_sheet_as_suite, default_case_type=default_case_type,
        auto_bind_api=auto_bind_api, duplicate_strategy=duplicate_strategy,
    )


@router.post("/projects/{project_id}/test-cases/import/confirm", response_model=ImportConfirmOut)
async def confirm_import_cases(
    project_id: int,
    file: UploadFile = File(...),
    file_format: str | None = Form(default=None),
    field_mapping: str | None = Form(default=None),
    duplicate_strategy: str = Form(default="skip"),
    partial_success: bool = Form(default=True),
    default_suite_id: int | None = Form(default=None),
    sheet_name: str | None = Form(default=None),
    sheet_names: str | None = Form(default=None),
    header_row: int | None = Form(default=None, ge=1, le=50),
    sheet_header_rows: str | None = Form(default=None),
    sheet_field_mappings: str | None = Form(default=None),
    use_sheet_as_suite: bool = Form(default=True),
    default_case_type: str = Form(default="manual"),
    auto_bind_api: bool = Form(default=False),
    preview_digest: str | None = Form(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ImportConfirmOut:
    return ImportExportService.confirm_import(
        db, auth, project_id, filename=file.filename or "cases.csv", payload=await file.read(),
        file_format=file_format, field_mapping=_parse_mapping_json(field_mapping),
        duplicate_strategy=duplicate_strategy, partial_success=partial_success, default_suite_id=default_suite_id,
        sheet_name=sheet_name, sheet_names=parse_sheet_names_json(sheet_names), header_row=header_row,
        sheet_header_rows=parse_sheet_header_rows_json(sheet_header_rows),
        sheet_field_mappings=parse_sheet_field_mappings_json(sheet_field_mappings),
        use_sheet_as_suite=use_sheet_as_suite, default_case_type=default_case_type,
        auto_bind_api=auto_bind_api, preview_digest=preview_digest,
    )


@router.post("/projects/{project_id}/test-cases/batch-update")
def batch_update_cases(
    project_id: int, body: TestCaseBatchUpdate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> dict[str, int]:
    return CaseService.batch_update_cases(db, auth, project_id, body)


@router.post("/projects/{project_id}/test-cases/batch-delete")
def batch_delete_cases(
    project_id: int, body: TestCaseBatchDelete, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> dict[str, int]:
    return CaseService.batch_delete_cases(db, auth, project_id, body)


@router.get("/projects/{project_id}/test-cases/{case_id}", response_model=TestCaseOut)
def get_case(
    project_id: int, case_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> TestCaseOut:
    return CaseService.get_case(db, auth, project_id, case_id)


@router.patch("/projects/{project_id}/test-cases/{case_id}", response_model=TestCaseOut)
def update_case(
    project_id: int,
    case_id: int,
    body: TestCaseUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestCaseOut:
    return CaseService.update_case(db, auth, project_id, case_id, body)


@router.delete("/projects/{project_id}/test-cases/{case_id}")
def delete_case(
    project_id: int,
    case_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    return CaseService.delete_case(db, auth, project_id, case_id)


@router.get("/projects/{project_id}/test-cases/{case_id}/revisions", response_model=list[TestCaseRevisionOut])
def list_case_revisions(
    project_id: int, case_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[TestCaseRevisionOut]:
    return CaseService.list_revisions(db, auth, project_id, case_id)


@router.get("/projects/{project_id}/test-cases/{case_id}/diff", response_model=TestCaseDiffOut)
def diff_case_revisions(
    project_id: int,
    case_id: int,
    from_version: int = Query(..., ge=1),
    to_version: int = Query(..., ge=1),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestCaseDiffOut:
    return CaseService.diff_revisions(
        db, auth, project_id, case_id, from_version=from_version, to_version=to_version
    )


@router.post("/projects/{project_id}/test-cases/{case_id}/rollback/{target_version}", response_model=TestCaseOut)
def rollback_case(
    project_id: int,
    case_id: int,
    target_version: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestCaseOut:
    return CaseService.rollback_case(db, auth, project_id, case_id, target_version)


@router.post("/projects/{project_id}/test-cases/{case_id}/clone", response_model=TestCaseOut, status_code=status.HTTP_201_CREATED)
def clone_case(
    project_id: int,
    case_id: int,
    body: TestCaseCloneRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestCaseOut:
    return CaseService.clone_case(db, auth, project_id, case_id, body)


@router.post("/projects/{project_id}/test-cases/{case_id}/review", response_model=TestCaseOut)
def review_case(
    project_id: int,
    case_id: int,
    body: TestCaseReviewRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestCaseOut:
    return CaseService.review_case(db, auth, project_id, case_id, body)


@router.post("/projects/{project_id}/test-cases/{case_id}/archive", response_model=TestCaseOut)
def archive_case(
    project_id: int, case_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> TestCaseOut:
    return CaseService.archive_case(db, auth, project_id, case_id, restore=False)


@router.post("/projects/{project_id}/test-cases/{case_id}/restore", response_model=TestCaseOut)
def restore_case(
    project_id: int, case_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> TestCaseOut:
    return CaseService.archive_case(db, auth, project_id, case_id, restore=True)
