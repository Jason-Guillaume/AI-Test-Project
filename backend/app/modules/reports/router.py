"""统一测试报告中心、真实 Allure 报告与安全 JUnit XML 导入 REST API 路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context, require_platform_admin
from app.core.pagination import PaginatedResponse
from app.modules.reports.allure_delivery import build_allure_asset_response
from app.modules.reports.allure_service import AllureReportService
from app.modules.reports.junit_import_service import JUnitImportService
from app.modules.reports.platform_dashboard_service import PlatformDashboardService
from app.modules.reports.report_service import ReportService
from app.modules.reports.schemas import (
    AllureCleanupRequest,
    AllureCleanupResult,
    AllureVersionOut,
    JUnitImportResponse,
    PublicReportCreate,
    PublicReportListItemOut,
    PublicReportOut,
    ReportCreateFromRunRequest,
    ReportDetailOut,
    ReportOut,
    ReportTrendPoint,
)

router = APIRouter(tags=["reports"])


@router.get("/admin/platform-dashboard")
def platform_dashboard(
    days: int = Query(14, ge=1, le=90),
    organization_id: int | None = Query(default=None),
    _admin: AuthContext = Depends(require_platform_admin),
    db: Session = Depends(get_db),
) -> dict:
    """平台运营看板（仅平台管理员）：按日执行量、状态分布、模型用量与可测量健康状态。"""
    return PlatformDashboardService.build(db, days=days, organization_id=organization_id)


@router.get("/projects/{project_id}/reports", response_model=PaginatedResponse[ReportOut])
def list_reports(
    project_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    report_type: str | None = Query(default=None),
    current_only: bool = Query(default=False),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[ReportOut]:
    return ReportService.list_reports(
        db, auth, project_id, page=page, page_size=page_size, report_type=report_type, current_only=current_only
    )


@router.post("/projects/{project_id}/reports/from-run", response_model=ReportOut, status_code=status.HTTP_201_CREATED)
def create_report_from_run(
    project_id: int,
    body: ReportCreateFromRunRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ReportOut:
    return ReportService.create_report_from_run(db, auth, project_id, body)


@router.get("/projects/{project_id}/reports/trend", response_model=list[ReportTrendPoint])
def report_trend(
    project_id: int,
    limit: int = Query(20, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[ReportTrendPoint]:
    return ReportService.get_trend(db, auth, project_id, limit=limit)


@router.get("/projects/{project_id}/reports/{report_id}", response_model=ReportDetailOut)
def get_report_detail(
    project_id: int,
    report_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ReportDetailOut:
    return ReportService.get_report_detail(db, auth, project_id, report_id)


@router.post("/projects/{project_id}/reports/{report_id}/retry-publish", response_model=ReportOut)
def retry_publish_report(
    project_id: int,
    report_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ReportOut:
    return ReportService.retry_publish_report(db, auth, project_id, report_id)


@router.delete("/projects/{project_id}/reports/{report_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_report(
    project_id: int,
    report_id: int,
    reason: str = Query(default="", max_length=255),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> None:
    ReportService.delete_report(db, auth, project_id, report_id, reason=reason)


@router.post("/projects/{project_id}/reports/{report_id}/share", response_model=PublicReportOut, status_code=status.HTTP_201_CREATED)
def share_report(
    project_id: int,
    report_id: int,
    body: PublicReportCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PublicReportOut:
    return ReportService.create_public_share(db, auth, project_id, report_id, body)


@router.get("/projects/{project_id}/report-shares", response_model=list[PublicReportListItemOut])
def list_report_shares(
    project_id: int,
    report_id: int | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[PublicReportListItemOut]:
    return ReportService.list_public_shares(db, auth, project_id, report_id=report_id)


@router.post("/projects/{project_id}/report-shares/{share_id}/revoke", status_code=status.HTTP_204_NO_CONTENT)
def revoke_report_share(
    project_id: int,
    share_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> None:
    ReportService.revoke_public_share(db, auth, project_id, share_id)


@router.get("/public/reports/{share_token}")
def view_public_report(share_token: str, db: Session = Depends(get_db)) -> dict:
    return ReportService.get_public_report(db, share_token)


# ─── JUnit XML 安全导入端点 ──────────────────────────────────────────────────


@router.post("/projects/{project_id}/reports/import-junit", response_model=JUnitImportResponse)
async def import_junit_xml_report(
    project_id: int,
    file: UploadFile = File(...),
    run_name: str = Form(default="JUnit XML 导入"),
    report_type: str = Form(default="local_pipeline"),
    idempotency_key: str | None = Form(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> JUnitImportResponse:
    xml_bytes = await file.read()
    return JUnitImportService.import_junit_xml(
        db,
        auth,
        project_id,
        xml_bytes=xml_bytes,
        filename=file.filename or "junit.xml",
        run_name=run_name,
        report_type=report_type,
        idempotency_key=idempotency_key,
    )


# ─── 真实 Allure 报告中心端点 ────────────────────────────────────────────────


@router.get("/projects/{project_id}/allure-reports", response_model=list[AllureVersionOut])
def list_allure_versions(
    project_id: int,
    report_id: int | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[AllureVersionOut]:
    return AllureReportService.list_versions(db, auth, project_id, report_id=report_id)


@router.get("/projects/{project_id}/allure-reports/paged", response_model=PaginatedResponse[AllureVersionOut])
def list_allure_versions_paged(
    project_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    report_id: int | None = Query(default=None),
    pipeline_id: int | None = Query(default=None),
    run_id: int | None = Query(default=None),
    source_type: str | None = Query(default=None),
    include_cleaned: bool = Query(default=True),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[AllureVersionOut]:
    return AllureReportService.list_versions_paged(
        db,
        auth,
        project_id,
        page=page,
        page_size=page_size,
        report_id=report_id,
        pipeline_id=pipeline_id,
        run_id=run_id,
        source_type=source_type,
        include_cleaned=include_cleaned,
        date_from=date_from,
        date_to=date_to,
        keyword=keyword,
    )


@router.post("/projects/{project_id}/allure-reports/upload", response_model=AllureVersionOut, status_code=status.HTTP_201_CREATED)
async def upload_allure_archive(
    project_id: int,
    file: UploadFile = File(...),
    source_type: str = Form(default="allure_static_bundle"),
    report_id: int | None = Form(default=None),
    run_id: int | None = Form(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AllureVersionOut:
    content = await file.read()
    return AllureReportService.upload_allure_archive(
        db,
        auth,
        project_id,
        source_type=source_type,
        filename=file.filename or f"{source_type}.zip",
        content=content,
        report_id=report_id,
        run_id=run_id,
    )


@router.get("/projects/{project_id}/allure-reports/{version_id}/view/{asset_path:path}")
@router.head("/projects/{project_id}/allure-reports/{version_id}/view/{asset_path:path}", include_in_schema=False)
def view_allure_static_asset(
    project_id: int,
    version_id: int,
    request: Request,
    asset_path: str = "",
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> Response:
    asset = AllureReportService.resolve_static_asset_descriptor(
        db, auth, project_id=project_id, version_id=version_id, asset_path=asset_path
    )
    # 鉴权结束后立即归还连接池，严禁跨静态文件流式传输占用数据库连接
    db.close()
    return build_allure_asset_response(asset, request)


@router.get("/public/reports/{share_token}/allure/{version_id}/view/{asset_path:path}")
@router.head("/public/reports/{share_token}/allure/{version_id}/view/{asset_path:path}", include_in_schema=False)
def view_public_allure_static_asset(
    share_token: str,
    version_id: int,
    request: Request,
    asset_path: str = "",
    db: Session = Depends(get_db),
) -> Response:
    asset = AllureReportService.resolve_static_asset_descriptor(
        db, None, version_id=version_id, asset_path=asset_path, public_share_token=share_token
    )
    # 鉴权结束后立即归还连接池，避免高并发查看触发 DB 连接池与线程池互锁饥饿
    db.close()
    return build_allure_asset_response(asset, request)


@router.get("/projects/{project_id}/allure-reports/{version_id}/download")
def download_allure_archive(
    project_id: int,
    version_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> FileResponse:
    art, path = AllureReportService.download_archive(db, auth, project_id, version_id)
    return FileResponse(path=path, media_type=art.content_type, filename=art.name)


@router.post("/projects/{project_id}/allure-reports/cleanup", response_model=AllureCleanupResult)
def cleanup_allure_storage(
    project_id: int,
    body: AllureCleanupRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AllureCleanupResult:
    return AllureReportService.cleanup_storage(db, auth, project_id, body)
