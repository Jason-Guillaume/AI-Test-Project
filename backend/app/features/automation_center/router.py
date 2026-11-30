"""自动化测试中心路由。

提供项目级流水线 MCP 连接管理、远端任务列表、自动化项目绑定、参数化构建触发与跟踪，
以及历史运行与 Allure 报告只读访问。原云效 Flow / Dagu 回调与 DAG 查询端点已移除。
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.core.database.session import get_db
from app.core.http.pagination import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from app.core.models.identity import User
from app.core.security.auth import get_current_user
from app.features.automation_center.schemas import (
    AutomationProjectCreate,
    AutomationProjectListResponse,
    AutomationProjectResponse,
    AutomationProjectUpdate,
    CodeBranchListResponse,
    CodeRepositoryCreate,
    CodeRepositoryListResponse,
    CodeRepositoryResponse,
    CodeRepositoryTestResponse,
    CodeRepositoryUpdate,
    ConnectionTestResponse,
    ConsoleLogResponse,
    ExecutionListResponse,
    ExecutionResponse,
    ExecutionTrigger,
    IntegrationCreate,
    IntegrationListResponse,
    IntegrationResponse,
    IntegrationUpdate,
    LocalExecutionTrigger,
    RemoteJobListResponse,
    ReportCompareResponse,
    ReportGrantResponse,
    ReportListResponse,
    ReportResponse,
)
from app.features.automation_center.services import AutomationCenterService, CodeRepositoryService
from app.features.automation_center.services.local_runner import LocalProfileOption, LocalVersion

router = APIRouter(tags=["自动化测试中心"])
_SERVICE = AutomationCenterService()
_REPO_SERVICE = CodeRepositoryService()
_MEDIA = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".txt": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".pdf": "application/pdf",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
}


@router.get("/projects/{project_id}/code-repositories", response_model=CodeRepositoryListResponse, summary="项目代码仓库列表")
def list_code_repositories(
    project_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user),
    page: int = Query(1, ge=1), page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
):
    """列出当前业务项目绑定的代码仓库（云效 Codeup）。"""
    return _REPO_SERVICE.list_repositories(db, project_id, user, page=page, page_size=page_size)


@router.post(
    "/projects/{project_id}/code-repositories", response_model=CodeRepositoryResponse,
    status_code=201, summary="绑定代码仓库",
)
def create_code_repository(
    project_id: int, body: CodeRepositoryCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """创建项目级 Codeup 代码仓库绑定，凭据加密存储。"""
    return _REPO_SERVICE.create_repository(db, project_id, body, user)


@router.patch("/code-repositories/{repo_id}", response_model=CodeRepositoryResponse, summary="更新代码仓库")
def update_code_repository(
    repo_id: int, body: CodeRepositoryUpdate, db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """更新代码仓库信息与默认分支；访问令牌留空沿用原值。"""
    return _REPO_SERVICE.update_repository(db, repo_id, body, user)


@router.delete("/code-repositories/{repo_id}", status_code=204, summary="删除代码仓库")
def delete_code_repository(repo_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """将未被活跃自动化项目引用的代码仓库移入回收站。"""
    _REPO_SERVICE.delete_repository(db, repo_id, user)


@router.post("/code-repositories/{repo_id}/test-connection", response_model=CodeRepositoryTestResponse, summary="测试代码仓库只读访问")
def test_code_repository_connection(
    repo_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """测试 Codeup 只读访问并识别远端默认分支。"""
    return _REPO_SERVICE.test_connection(db, repo_id, user)


@router.get("/code-repositories/{repo_id}/branches", response_model=CodeBranchListResponse, summary="查询代码仓库真实分支")
def list_code_repository_branches(
    repo_id: int,
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100),
    search: str | None = Query(None, max_length=200),
    fetch_all: bool = Query(False),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """调用 Codeup 官方接口实时查询分支列表与最新提交 SHA。"""
    return _REPO_SERVICE.list_branches(
        db, repo_id, user, page=page, per_page=per_page, search=search, fetch_all=fetch_all,
    )


@router.get("/projects/{project_id}/automation-integrations", response_model=IntegrationListResponse, summary="流水线 MCP 连接列表")
def list_integrations(
    project_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user),
    page: int = Query(1, ge=1), page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
):
    """列出项目的流水线 MCP 连接。"""
    return _SERVICE.list_integrations(db, project_id, user, page=page, page_size=page_size)


@router.post(
    "/projects/{project_id}/automation-integrations", response_model=IntegrationResponse,
    status_code=201, summary="创建流水线 MCP 连接",
)
def create_integration(
    project_id: int, body: IntegrationCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """创建项目级流水线 MCP 连接。"""
    return _SERVICE.create_integration(db, project_id, body, user)


@router.patch("/automation-integrations/{config_id}", response_model=IntegrationResponse, summary="更新流水线 MCP 连接")
def update_integration(
    config_id: int, body: IntegrationUpdate, db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """更新项目级流水线 MCP 连接。"""
    return _SERVICE.update_integration(db, config_id, body, user)


@router.delete("/automation-integrations/{config_id}", status_code=204, summary="删除流水线 MCP 连接")
def delete_integration(config_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """删除流水线 MCP 连接。"""
    _SERVICE.delete_integration(db, config_id, user)


@router.post("/automation-integrations/{config_id}/test-connection", response_model=ConnectionTestResponse, summary="测试 MCP 连接与工具能力")
def test_connection(
    config_id: int, pipeline_id: str | None = Query(None, max_length=255),
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """仅执行 MCP 握手与工具发现，绝不触发构建。"""
    return _SERVICE.test_connection(db, config_id, user, pipeline_id)


@router.get("/automation-integrations/{config_id}/jobs", response_model=RemoteJobListResponse, summary="列出远端流水线任务")
def list_remote_jobs(
    config_id: int,
    parent_full_name: str | None = Query(None, max_length=255),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """通过 MCP 列出指定连接下可绑定的远端任务（如 Jenkins Job）。"""
    return _SERVICE.list_jobs(db, config_id, user, parent_full_name=parent_full_name)


@router.get("/projects/{project_id}/automation-projects", response_model=AutomationProjectListResponse, summary="自动化项目列表")
def list_projects(
    project_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user),
    page: int = Query(1, ge=1), page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    keyword: str | None = None,
):
    """列出自动化项目。"""
    return _SERVICE.list_projects(db, project_id, user, page=page, page_size=page_size, keyword=keyword)


@router.post(
    "/projects/{project_id}/automation-projects", response_model=AutomationProjectResponse,
    status_code=201, summary="创建自动化项目",
)
def create_project(
    project_id: int, body: AutomationProjectCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """创建自动化项目并绑定 MCP 连接与远端任务。"""
    return _SERVICE.create_project(db, project_id, body, user)


@router.patch("/automation-projects/{automation_project_id}", response_model=AutomationProjectResponse, summary="更新或重新绑定自动化项目")
def update_project(
    automation_project_id: int, body: AutomationProjectUpdate,
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """更新自动化项目，或重新绑定待绑定旧项目。"""
    return _SERVICE.update_project(db, automation_project_id, body, user)


@router.delete("/automation-projects/{automation_project_id}", status_code=204, summary="删除自动化项目")
def delete_project(
    automation_project_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """删除自动化项目。"""
    _SERVICE.delete_project(db, automation_project_id, user)


@router.post(
    "/automation-projects/{automation_project_id}/verify", response_model=ConnectionTestResponse, summary="验证自动化项目绑定",
)
def verify_project(
    automation_project_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """只读验证项目绑定的 MCP 连接与远端任务。"""
    return _SERVICE.verify_project(db, automation_project_id, user)


@router.post(
    "/automation-projects/{automation_project_id}/local-executions", response_model=ExecutionResponse,
    status_code=201, summary="在本机开发后端运行脚本",
)
def trigger_local_execution(
    automation_project_id: int, body: LocalExecutionTrigger, request: Request,
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """从已授权的本机执行配置选择脚本，保存实际退出状态。"""
    return _SERVICE.trigger_local(db, automation_project_id, body, user, request.client.host if request.client else "")


@router.get("/projects/{project_id}/automation-local-profiles", response_model=list[LocalProfileOption])
def list_local_profiles(
    project_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """列出该用户在本机配置中可选择的脚本和环境。"""
    return _SERVICE.list_local_profiles(db, project_id, user, request.client.host if request.client else "")


@router.get("/projects/{project_id}/automation-local-version", response_model=LocalVersion)
def get_local_version(
    project_id: int, profile: str, request: Request,
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """返回选定工作区当前检出的分支和提交。"""
    return _SERVICE.get_local_version(db, project_id, user, request.client.host if request.client else "", profile)


@router.post(
    "/automation-projects/{automation_project_id}/executions", response_model=ExecutionResponse,
    status_code=201, summary="触发参数化构建",
)
def trigger_execution(
    automation_project_id: int, body: ExecutionTrigger,
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    """手动触发参数化构建；相同幂等键返回同一次执行，超时返回待核对不盲目重试。"""
    if idempotency_key and not body.idempotency_key:
        body = body.model_copy(update={"idempotency_key": idempotency_key})
    return _SERVICE.trigger(db, automation_project_id, body, user)


@router.get("/projects/{project_id}/automation-executions", response_model=ExecutionListResponse, summary="自动化执行历史")
def list_executions(
    project_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user),
    page: int = Query(1, ge=1), page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    automation_project_id: int | None = None, status: str | None = None, branch: str | None = None,
    environment_name: str | None = None, started_from: datetime | None = None, started_to: datetime | None = None,
    provider_type: str | None = None, pipeline_id: str | None = Query(None, max_length=255),
):
    """列出自动化执行历史（包含已归档历史记录）。"""
    return _SERVICE.list_executions(
        db, project_id, user, page=page, page_size=page_size, automation_project_id=automation_project_id,
        status=status, branch=branch, environment_name=environment_name,
        started_from=started_from, started_to=started_to,
        provider_type=provider_type, pipeline_id=pipeline_id,
    )


@router.get("/automation-executions/{execution_id}", response_model=ExecutionResponse, summary="自动化执行详情")
def get_execution(execution_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """读取自动化执行详情。"""
    return _SERVICE.get_execution(db, execution_id, user)


@router.get("/automation-executions/{execution_id}/console-log", response_model=ConsoleLogResponse, summary="获取构建控制台日志")
def get_execution_console_log(
    execution_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """读取平台保存或 MCP 实例暴露工具提供的执行日志。"""
    return _SERVICE.get_console_log(db, execution_id, user)


@router.post("/automation-executions/{execution_id}/cancel", response_model=ExecutionResponse, summary="取消构建")
def cancel_execution(execution_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """按实例暴露的取消工具停止构建。"""
    return _SERVICE.cancel(db, execution_id, user)


@router.post("/automation-executions/{execution_id}/sync", response_model=ExecutionResponse, summary="同步构建状态")
def sync_execution(execution_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """立即同步本次 MCP 构建状态。"""
    return _SERVICE.sync_execution(db, execution_id, user)


@router.get("/projects/{project_id}/automation-reports", response_model=ReportListResponse, summary="Allure 报告列表")
def list_reports(
    project_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user),
    page: int = Query(1, ge=1), page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    automation_project_id: int | None = None, environment_name: str | None = None, branch: str | None = None,
    started_from: datetime | None = None, started_to: datetime | None = None,
):
    """列出 Allure 报告。"""
    return _SERVICE.list_reports(
        db, project_id, user, page=page, page_size=page_size, automation_project_id=automation_project_id,
        environment_name=environment_name, branch=branch, started_from=started_from, started_to=started_to,
    )


@router.get("/projects/{project_id}/automation-report-trend", response_model=list[ReportResponse], summary="Allure 历史趋势")
def report_trend(
    project_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user),
    automation_project_id: int | None = None, environment_name: str | None = None, branch: str | None = None,
):
    """读取报告趋势。"""
    return _SERVICE.trend(
        db, project_id, user, automation_project_id=automation_project_id,
        environment_name=environment_name, branch=branch,
    )


@router.get("/automation-reports/compare", response_model=ReportCompareResponse, summary="对比两次 Allure 报告")
def compare_reports(
    left_id: int = Query(ge=1), right_id: int = Query(ge=1),
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """对比两次报告统计。"""
    return _SERVICE.compare_reports(db, left_id, right_id, user)


@router.get("/automation-reports/{report_id}", response_model=ReportResponse, summary="Allure 报告详情")
def get_report(report_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """读取 Allure 报告统计。"""
    return _SERVICE.get_report(db, report_id, user)


@router.post("/automation-reports/{report_id}/view-grant", response_model=ReportGrantResponse, summary="签发报告访问凭据")
def issue_grant(report_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """签发报告文件访问凭据。"""
    return _SERVICE.issue_grant(db, report_id, user)


@router.get("/automation-reports/{report_id}/download", summary="下载 Allure 报告压缩包")
def download_report(report_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """下载完整报告压缩包。"""
    path = _SERVICE.report_archive(db, report_id, user)
    return FileResponse(path, media_type="application/zip", filename=f"allure-{report_id}.zip")


@router.get("/automation-reports/{report_id}/content/{token}/{file_path:path}", summary="读取 Allure 报告文件")
def report_file(report_id: int, token: str, file_path: str, db: Session = Depends(get_db)):
    """按短期凭据返回报告静态文件。"""
    path = _SERVICE.open_report_file(db, report_id, token, file_path)
    return FileResponse(path, media_type=_MEDIA.get(path.suffix.lower(), "application/octet-stream"), headers={
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "frame-ancestors 'self'; base-uri 'none'; object-src 'none'",
        "X-Frame-Options": "SAMEORIGIN",
        "Access-Control-Allow-Origin": "*",
        "Cache-Control": "private, max-age=60",
    })
