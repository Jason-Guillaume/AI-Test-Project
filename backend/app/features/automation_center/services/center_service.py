"""自动化测试中心业务服务。

负责项目级流水线 MCP 连接管理、项目与远端任务绑定、参数化构建触发与状态追踪、
历史执行与 Allure 报告只读查询，以及飞书通知。
所有跨项目访问统一返回 404，所有外发 MCP 请求均经由项目出站策略校验。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Iterator

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.http.errors import bad_request, conflict, not_found
from app.core.http.pagination import paginate
from app.core.models.identity import User
from app.core.security.crypto import decrypt_secret, encrypt_secret
from app.execution.http.outbound_policy import resolve_project_outbound_target
from app.features.automation_center.models.entities import (
    AutomationArtifact,
    AutomationCodeRepository,
    AutomationExecution,
    AutomationExecutionIdempotency,
    AutomationIntegrationConfig,
    AutomationPipeline,
    AutomationProject,
    AutomationReport,
    AutomationReportGrant,
)
from app.features.automation_center.providers.base import AutomationProvider, ProviderError
from app.features.automation_center.providers.factory import provider_factory
from app.features.automation_center.schemas import (
    AutomationProjectCreate,
    AutomationProjectListResponse,
    AutomationProjectResponse,
    AutomationProjectUpdate,
    CheckoutParamConfig,
    ConnectionTestResponse,
    ConsoleLogResponse,
    ExecutionListResponse,
    ExecutionResponse,
    ExecutionTrigger,
    LocalExecutionTrigger,
    IntegrationCreate,
    IntegrationListResponse,
    IntegrationResponse,
    IntegrationUpdate,
    RemoteJobItem,
    RemoteJobListResponse,
    ReportCompareResponse,
    ReportGrantResponse,
    ReportListResponse,
    ReportResponse,
)
from app.features.automation_center.services import local_runner
from app.features.automation_center.services import storage
from app.features.automation_center.services.card import build_automation_card
from app.features.automation_center.services.repository_service import CodeRepositoryService
from app.features.automation_center.services.stats import TERMINAL_STATUSES
from app.platform.notifications.models.channel import NotificationChannel
from app.platform.notifications.services.feishu_service import FeishuNotificationService
from app.platform.projects.services.access_service import get_project_or_404, require_writable_project

logger = logging.getLogger(__name__)
_IDEMPOTENCY_TTL = timedelta(hours=24)
_ENV_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_SECRET_KEY = re.compile(r"(?i)(secret|token|password|webhook|credential|api[_-]?key|private[_-]?key)")
_SECRET_VALUE = re.compile(
    r"(?i)(secret|token|password|webhook_url|credential|api[_-]?key|private[_-]?key|authorization)\s*[:=]\s*\S+",
)
_PAT = re.compile(r"pt-[A-Za-z0-9_*\-]{6,}")


def _sha(data: bytes) -> str:
    """计算内容 SHA-256 摘要。"""
    return hashlib.sha256(data).hexdigest()


def _redact(text: str, extra_secrets: tuple[str, ...] = (), *, limit: int | None = 20_000) -> str:
    """清理日志或错误信息中可能出现的密钥与令牌并截断。"""
    cleaned = text.replace("\x00", "")
    for secret in extra_secrets:
        if secret:
            cleaned = cleaned.replace(secret, "***")
    cleaned = _PAT.sub("pt-***", cleaned)
    cleaned = _SECRET_VALUE.sub(lambda match: f"{match.group(1)}=***", cleaned)
    return cleaned[:limit]


def _commits_match(expected: str, actual: str) -> bool:
    """比较触发时解析的目标 SHA 与构建回传的实际检出 SHA（兼容短 SHA 前缀）。"""
    exp = expected.strip().lower()
    act = actual.strip().lower()
    if not exp or not act:
        return False
    if exp == act:
        return True
    shorter, longer = (exp, act) if len(exp) <= len(act) else (act, exp)
    return len(shorter) >= 7 and longer.startswith(shorter)


class AutomationCenterService:
    """流水线 MCP 接入、自动化项目、执行追踪与历史报告统一服务。"""

    def __init__(self) -> None:
        self._feishu = FeishuNotificationService()
        self._repos = CodeRepositoryService()

    # ---------------------------------------------------------------- 流水线 MCP 连接

    def list_integrations(
        self, db: Session, project_id: int, actor: User, *, page: int, page_size: int,
    ) -> IntegrationListResponse:
        """列出当前业务项目的流水线 MCP 连接（含只读的历史归档连接）。"""
        get_project_or_404(db, project_id, actor)
        query = db.query(AutomationIntegrationConfig).filter_by(project_id=project_id).order_by(
            AutomationIntegrationConfig.id.desc(),
        )
        page_data = paginate(query, page, page_size)
        return IntegrationListResponse(
            items=[self._integration_response(row) for row in page_data["items"]],
            total=page_data["total"], page=page_data["page"], page_size=page_data["page_size"],
        )

    def create_integration(
        self, db: Session, project_id: int, body: IntegrationCreate, actor: User,
    ) -> IntegrationResponse:
        """创建项目级流水线 MCP 连接；凭据在入库前使用 Fernet 加密。"""
        require_writable_project(db, project_id, actor)
        secret_encrypted = (
            encrypt_secret(body.mcp_secret)
            if body.mcp_auth_type in {"bearer", "basic"} and body.mcp_secret
            else None
        )
        row = AutomationIntegrationConfig(
            project_id=project_id,
            name=body.name.strip(),
            provider_type="MCP",
            enabled=body.enabled,
            mcp_endpoint=body.mcp_endpoint,
            mcp_auth_type=body.mcp_auth_type,
            mcp_username=body.mcp_username if body.mcp_auth_type == "basic" else None,
            mcp_secret_encrypted=secret_encrypted,
            mcp_server_profile=body.mcp_server_profile,
            mcp_tool_mapping=body.mcp_tool_mapping or {},
            connection_status="unknown",
            executable_ready=False,
            discovered_tools_json=[],
            capabilities_json={},
            api_base_url="",
            organization_id="",
            deployment="central",
            access_token_encrypted="",
            callback_key=secrets.token_urlsafe(18),
            callback_secret_encrypted="",
            default_timeout_seconds=body.default_timeout_seconds,
            created_by=actor.id,
        )
        db.add(row)
        self._commit_unique(db, "同名流水线 MCP 连接已存在")
        db.refresh(row)
        return self._integration_response(row)

    def update_integration(
        self, db: Session, config_id: int, body: IntegrationUpdate, actor: User,
    ) -> IntegrationResponse:
        """更新项目级 MCP 连接；凭据留空沿用原加密值，连接变更后重置检测状态。"""
        row = self._config_for_write(db, config_id, actor)
        if row.provider_type != "MCP":
            raise bad_request("已归档的旧平台连接只读，不能编辑；请新建流水线 MCP 连接")

        new_auth_type = body.mcp_auth_type if body.mcp_auth_type is not None else row.mcp_auth_type
        new_username = body.mcp_username if body.mcp_username is not None else row.mcp_username
        new_secret = body.mcp_secret if body.mcp_secret else None

        if new_auth_type == "bearer" and not (new_secret or row.mcp_secret_encrypted):
            raise bad_request("Bearer 认证必须填写访问令牌")
        if new_auth_type == "basic":
            if not new_username:
                raise bad_request("Basic 认证必须填写用户名")
            if not (new_secret or row.mcp_secret_encrypted):
                raise bad_request("Basic 认证必须填写 API Token")

        connection_changed = (
            (body.mcp_endpoint is not None and body.mcp_endpoint != row.mcp_endpoint)
            or (body.mcp_auth_type is not None and body.mcp_auth_type != row.mcp_auth_type)
            or (body.mcp_username is not None and body.mcp_username != row.mcp_username)
            or (body.mcp_tool_mapping is not None and body.mcp_tool_mapping != (row.mcp_tool_mapping or {}))
            or bool(new_secret)
        )

        if body.name is not None:
            row.name = body.name.strip()
        if body.mcp_endpoint is not None:
            row.mcp_endpoint = body.mcp_endpoint
        row.mcp_auth_type = new_auth_type
        if new_auth_type == "none":
            row.mcp_username = None
            row.mcp_secret_encrypted = None
        elif new_auth_type == "bearer":
            row.mcp_username = None
            if new_secret:
                row.mcp_secret_encrypted = encrypt_secret(new_secret)
        else:
            row.mcp_username = new_username
            if new_secret:
                row.mcp_secret_encrypted = encrypt_secret(new_secret)

        if body.mcp_server_profile is not None:
            row.mcp_server_profile = body.mcp_server_profile
        if body.mcp_tool_mapping is not None:
            row.mcp_tool_mapping = body.mcp_tool_mapping
        if body.enabled is not None:
            row.enabled = body.enabled
        if body.default_timeout_seconds is not None:
            row.default_timeout_seconds = body.default_timeout_seconds

        if connection_changed:
            # 凭据、地址或工具映射变化后清空旧缓存，强制重新检测。
            row.connection_status = "unknown"
            row.executable_ready = False
            row.discovered_tools_json = []
            row.capabilities_json = {}
            row.last_error = None

        self._commit_unique(db, "同名流水线 MCP 连接已存在")
        db.refresh(row)
        return self._integration_response(row)

    def delete_integration(self, db: Session, config_id: int, actor: User) -> None:
        """将未被活跃自动化项目引用的连接配置移入回收站。"""
        from app.lifecycle.service import delete_resource

        row = (
            db.query(AutomationIntegrationConfig).execution_options(include_deleted=True)
            .filter(AutomationIntegrationConfig.id == config_id).first()
        )
        if row is None:
            raise not_found("接入配置不存在")
        require_writable_project(db, row.project_id, actor)
        delete_resource(db, "automation_integration", config_id, actor=actor, project_id=row.project_id)

    def test_connection(
        self, db: Session, config_id: int, actor: User, pipeline_id: str | None = None,
    ) -> ConnectionTestResponse:
        """执行 MCP 握手与只读工具发现，分别记录连接成功与可执行流水线状态。"""
        row = self._config_for_write(db, config_id, actor)
        if row.provider_type != "MCP":
            raise bad_request("已归档的旧平台连接不再支持测试，请使用流水线 MCP 连接")
        self._assert_outbound_allowed(db, row)

        now = datetime.now()
        try:
            with self._provider_session(row) as provider:
                result = provider.test_connection(pipeline_id)
        except ProviderError as exc:
            safe_error = self._sanitize_error(row, str(exc))
            row.connection_status = "error"
            row.executable_ready = False
            row.last_checked_at = now
            row.last_error = safe_error[:500]
            db.commit()
            raise bad_request(safe_error) from exc

        row.connection_status = "connected"
        row.executable_ready = result.executable_ready
        row.discovered_tools_json = result.discovered_tools
        row.capabilities_json = result.capabilities
        row.last_checked_at = now
        row.last_error = None if result.executable_ready else result.message[:500]
        db.commit()
        return ConnectionTestResponse(
            ok=result.ok,
            executable_ready=result.executable_ready,
            message=result.message,
            service_version=result.service_version,
            server_name=result.server_name,
            discovered_tools=result.discovered_tools,
            capabilities=result.capabilities,
            missing_required_tools=result.missing_required_tools,
        )

    def list_jobs(
        self,
        db: Session,
        config_id: int,
        actor: User,
        *,
        parent_full_name: str | None = None,
    ) -> RemoteJobListResponse:
        """通过 MCP 列出指定连接下可绑定的远端任务（如 Jenkins Job）。"""
        row = self._config_for_read(db, config_id, actor)
        if row.provider_type != "MCP":
            raise bad_request("已归档的旧平台连接不支持列出远端任务")
        if not row.enabled:
            raise bad_request("该流水线 MCP 连接已停用")
        self._assert_outbound_allowed(db, row)
        try:
            with self._provider_session(row) as provider:
                jobs = provider.list_jobs(parent_full_name=parent_full_name)
        except ProviderError as exc:
            raise bad_request(self._sanitize_error(row, str(exc))) from exc
        return RemoteJobListResponse(
            items=[
                RemoteJobItem(
                    full_name=item.full_name,
                    name=item.name,
                    url=item.url,
                    description=item.description,
                    buildable=item.buildable,
                    parameters=list(item.parameters),
                    parameterized=item.parameterized,
                )
                for item in jobs
            ]
        )

    # ---------------------------------------------------------------- 自动化项目

    def list_projects(
        self, db: Session, project_id: int, actor: User, *, page: int, page_size: int, keyword: str | None,
    ) -> AutomationProjectListResponse:
        """列出自动化项目，附带绑定状态与最近执行摘要。"""
        get_project_or_404(db, project_id, actor)
        query = db.query(AutomationProject).filter_by(project_id=project_id)
        if keyword and keyword.strip():
            query = query.filter(AutomationProject.name.ilike(f"%{keyword.strip()}%"))
        query = query.order_by(AutomationProject.id.desc())
        page_data = paginate(query, page, page_size)
        return AutomationProjectListResponse(
            items=[self._project_response(db, row) for row in page_data["items"]],
            total=page_data["total"], page=page_data["page"], page_size=page_data["page_size"],
        )

    def create_project(
        self, db: Session, project_id: int, body: AutomationProjectCreate, actor: User,
    ) -> AutomationProjectResponse:
        """创建自动化项目，按需绑定项目级流水线和代码仓库。"""
        require_writable_project(db, project_id, actor)
        config = (
            self._owned_mcp_config(db, project_id, body.integration_config_id)
            if body.integration_config_id is not None else None
        )
        repo: AutomationCodeRepository | None = None
        if body.code_repository_id is not None:
            # 跨项目校验：代码仓库必须属于当前项目，否则按不存在返 404。
            repo = self._repos.owned_repository(db, project_id, body.code_repository_id)

        repository_url = body.repository_url.strip() or (repo.repository_url if repo else "")
        repository_id = body.repository_id.strip() or (repo.repository_id if repo else "")
        if repo is not None:
            default_branch = body.default_branch.strip() or repo.default_branch or (repo.remote_default_branch or "")
            if not default_branch:
                raise bad_request("绑定的代码仓库尚未识别默认分支，请先选择默认分支")
        else:
            default_branch = body.default_branch.strip() or "master"

        checkout_cfg = (body.checkout_param_config or CheckoutParamConfig()).model_dump()
        pipeline_params = self._public_params(body.pipeline_params)
        self._ensure_channel(db, project_id, body.notification_channel_id)
        row = AutomationProject(
            project_id=project_id,
            integration_config_id=config.id if config else None,
            code_repository_id=repo.id if repo else None,
            checkout_param_config=checkout_cfg,
            binding_status="BOUND" if config else "LOCAL_ONLY",
            legacy_provider_type=None,
            name=body.name.strip(),
            description=body.description,
            repository_url=repository_url,
            repository_id=repository_id[:64],
            default_branch=default_branch,
            default_environment=body.default_environment.strip(),
            pytest_args=body.pytest_args.strip(),
            test_tags=body.test_tags.strip(),
            test_scope=body.test_scope.strip(),
            pipeline_params=pipeline_params,
            timeout_seconds=body.timeout_seconds,
            notification_channel_id=body.notification_channel_id,
            notify_condition=body.notify_condition,
            created_by=actor.id,
        )
        db.add(row)
        try:
            db.flush()
        except IntegrityError as exc:
            db.rollback()
            raise conflict("同名自动化项目已存在") from exc
        if config:
            db.add(AutomationPipeline(
                automation_project_id=row.id,
                integration_config_id=config.id,
                name=body.pipeline_name.strip() or body.pipeline_id,
                pipeline_id=body.pipeline_id,
                is_default=True,
            ))
        db.commit()
        db.refresh(row)
        return self._project_response(db, row)

    def update_project(
        self, db: Session, automation_project_id: int, body: AutomationProjectUpdate, actor: User,
    ) -> AutomationProjectResponse:
        """更新自动化项目；支持将「待重新绑定」的旧项目绑定到新的 MCP 连接、代码仓库与远端任务。"""
        row = self._automation_for(db, automation_project_id, actor, write=True)
        was_local = row.integration_config_id is None
        rebinding = False
        if body.integration_config_id is not None and body.integration_config_id != row.integration_config_id:
            new_config = self._owned_mcp_config(db, row.project_id, body.integration_config_id)
            row.integration_config_id = new_config.id
            rebinding = True

        bound_config = db.get(AutomationIntegrationConfig, row.integration_config_id) if row.integration_config_id else None
        if row.integration_config_id is not None and bound_config is None:
            raise not_found("接入配置不存在")
        if bound_config is not None and bound_config.provider_type != "MCP":
            raise bad_request("该项目原执行平台已下线，请先重新绑定一个流水线平台连接")

        pipeline = self._default_pipeline(db, row) if not was_local else None
        if rebinding:
            if not body.pipeline_id:
                raise bad_request("切换流水线平台连接时必须明确指定新的远端任务（Job）")
            row.binding_status = "BOUND"
            if pipeline is None:
                pipeline = AutomationPipeline(
                    automation_project_id=row.id, integration_config_id=bound_config.id,
                    pipeline_id=body.pipeline_id, is_default=True,
                )
                db.add(pipeline)
            else:
                pipeline.integration_config_id = bound_config.id
            # 重新绑定成功后默认重新启用（除非请求显式传入 enabled=False）
            if body.enabled is None:
                row.enabled = True
        elif row.binding_status == "REBIND_REQUIRED":
            raise bad_request("该项目处于待重新绑定状态，请先选择有效的流水线平台连接并指定远端任务")

        if body.clear_code_repository:
            row.code_repository_id = None
        elif body.code_repository_id is not None:
            repo = self._repos.owned_repository(db, row.project_id, body.code_repository_id)
            row.code_repository_id = repo.id
            if body.repository_url is None and repo.repository_url:
                row.repository_url = repo.repository_url
            if body.repository_id is None and repo.repository_id:
                row.repository_id = repo.repository_id[:64]
            if body.default_branch is None and not row.default_branch:
                resolved_branch = repo.default_branch or (repo.remote_default_branch or "")
                if not resolved_branch:
                    raise bad_request("绑定的代码仓库尚未识别默认分支，请明确选择默认分支")
                row.default_branch = resolved_branch

        for field in (
            "name", "description", "repository_url", "repository_id", "default_branch",
            "default_environment", "pytest_args", "test_tags", "test_scope",
        ):
            value = getattr(body, field)
            if value is not None:
                cleaned = value.strip()
                if field == "repository_id":
                    cleaned = cleaned[:64]
                setattr(row, field, cleaned)
        if body.checkout_param_config is not None:
            row.checkout_param_config = body.checkout_param_config.model_dump()
        if body.pipeline_params is not None:
            row.pipeline_params = self._public_params(body.pipeline_params)
        if body.timeout_seconds is not None:
            row.timeout_seconds = body.timeout_seconds
        if body.notify_condition is not None:
            row.notify_condition = body.notify_condition
        if body.enabled is not None:
            row.enabled = body.enabled
        if body.clear_notification_channel:
            row.notification_channel_id = None
        elif body.notification_channel_id is not None:
            self._ensure_channel(db, row.project_id, body.notification_channel_id)
            row.notification_channel_id = body.notification_channel_id
        if body.pipeline_id is not None:
            if pipeline is None:
                raise bad_request("请先选择项目下的流水线连接")
            pipeline.pipeline_id = body.pipeline_id
            pipeline.integration_config_id = bound_config.id
            if body.pipeline_name is not None:
                pipeline.name = body.pipeline_name.strip() or body.pipeline_id
        elif body.pipeline_name is not None and pipeline is not None:
            pipeline.name = body.pipeline_name.strip() or pipeline.pipeline_id

        self._commit_unique(db, "同名自动化项目或流水线已存在")
        db.refresh(row)
        return self._project_response(db, row)

    def delete_project(self, db: Session, automation_project_id: int, actor: User) -> None:
        """将自动化项目移入回收站。执行记录、报告文件和流水线绑定都保留。"""
        from app.lifecycle.service import delete_resource

        row = (
            db.query(AutomationProject).execution_options(include_deleted=True)
            .filter(AutomationProject.id == automation_project_id).first()
        )
        if row is None:
            raise not_found("自动化项目不存在")
        require_writable_project(db, row.project_id, actor)
        delete_resource(
            db, "automation_project", automation_project_id, actor=actor, project_id=row.project_id,
        )

    def verify_project(self, db: Session, automation_project_id: int, actor: User) -> ConnectionTestResponse:
        """只读校验项目绑定的 MCP 连接与远端任务是否存在，绝不触发构建。"""
        row = self._automation_for(db, automation_project_id, actor, write=True)
        if row.binding_status == "REBIND_REQUIRED":
            raise bad_request("该项目处于待重新绑定状态，请先绑定流水线 MCP 连接")
        if row.integration_config_id is None:
            raise bad_request("该自动化项目未配置流水线")
        pipeline = self._default_pipeline(db, row)
        config_id = pipeline.integration_config_id or row.integration_config_id
        config = self._owned_mcp_config(db, row.project_id, config_id)
        return self.test_connection(db, config.id, actor, pipeline.pipeline_id)

    # ---------------------------------------------------------------- 执行与追踪

    def trigger(
        self, db: Session, automation_project_id: int, body: ExecutionTrigger, actor: User,
    ) -> ExecutionResponse:
        """手动触发参数化构建；触发前校验所选分支与目标提交 SHA，并发按运行标识精确关联。"""
        project = self._automation_for(db, automation_project_id, actor, write=True)
        if project.binding_status == "REBIND_REQUIRED":
            raise bad_request("该项目原平台已下线，处于待重新绑定状态，不能发起执行")
        if project.integration_config_id is None:
            raise bad_request("该自动化项目未配置流水线，请选择本地脚本执行")
        if not project.enabled:
            raise bad_request("自动化项目已停用")

        pipeline = self._pipeline_for_trigger(db, project, body.pipeline_id)
        config_id = pipeline.integration_config_id or project.integration_config_id
        config = self._owned_mcp_config(db, project.project_id, config_id)
        if not config.enabled:
            raise bad_request("绑定的流水线平台连接已停用")
        self._assert_outbound_allowed(db, config)

        if body.idempotency_key and not re.fullmatch(r"[A-Za-z0-9_.:-]{8,120}", body.idempotency_key):
            raise bad_request("幂等键不合法")
        fingerprint = self._request_fingerprint(body, project, pipeline.pipeline_id)
        existing = self._existing_idempotent_execution(db, project.id, body.idempotency_key, fingerprint)
        if existing is not None:
            return self._execution_response(db, existing)
        self._purge_expired_idempotency(db)

        branch = (body.branch if body.branch is not None else project.default_branch).strip()
        repo: AutomationCodeRepository | None = None
        expected_commit_sha = ""
        repository_name = ""
        repository_url = project.repository_url or ""
        if project.code_repository_id is not None:
            # 绑定了代码仓库时：触发前必须向 Codeup 校验所选分支真实存在并解析最新提交 SHA。
            repo = self._repos.owned_repository(db, project.project_id, project.code_repository_id)
            if not branch:
                raise bad_request("请选择要执行测试的远端分支")
            branch_info = self._repos.resolve_branch_commit(db, repo, branch)
            expected_commit_sha = branch_info.commit_sha[:64]
            repository_name = repo.name
            repository_url = repo.repository_url or repository_url

        checkout_cfg = CheckoutParamConfig(**(project.checkout_param_config or {}))

        execution = AutomationExecution(
            project_id=project.project_id,
            automation_project_id=project.id,
            pipeline_binding_id=pipeline.id,
            integration_config_id=config.id,
            code_repository_id=repo.id if repo else None,
            repository_name=repository_name,
            repository_url=repository_url,
            provider_type="MCP",
            external_pipeline_id=pipeline.pipeline_id,
            trigger_source="MANUAL",
            status="PENDING",
            dispatch_state="PENDING",
            sync_stopped=False,
            branch=branch,
            expected_commit_sha=expected_commit_sha,
            actual_commit_sha="",
            commit_match_status="UNKNOWN",
            checkout_warning="",
            environment_name=(body.environment_name if body.environment_name is not None else project.default_environment).strip(),
            pytest_args=(body.pytest_args if body.pytest_args is not None else project.pytest_args).strip(),
            test_tags=(body.test_tags if body.test_tags is not None else project.test_tags).strip(),
            test_scope=(body.test_scope if body.test_scope is not None else project.test_scope).strip(),
            notify_status="WAITING",
            created_by=actor.id,
        )
        db.add(execution)
        db.flush()
        execution.platform_run_token = f"atp-{execution.id}-{secrets.token_hex(6)}"
        params = self._execution_params(
            project,
            pipeline,
            execution,
            body.extra_params,
            checkout_cfg=checkout_cfg,
        )
        execution.run_params = params
        execution.timeout_at = datetime.now() + timedelta(seconds=project.timeout_seconds)

        try:
            with self._provider_session(config) as provider:
                # 触发前只读检查远端 Job 参数声明：若明确不支持所选分支/提交参数则拒绝盲目触发，防止跑错分支。
                declared_params = provider.inspect_job_parameters(pipeline.pipeline_id)
                if declared_params is not None and branch:
                    expected_keys = [
                        key for key in (
                            checkout_cfg.branch_param,
                            checkout_cfg.commit_param if checkout_cfg.pass_commit_sha else "",
                        )
                        if key
                    ]
                    if expected_keys and not any(key in declared_params for key in expected_keys):
                        db.rollback()
                        declared_desc = "、".join(declared_params) if declared_params else "无（非参数化 Job）"
                        branch_placeholder = checkout_cfg.branch_param or "BRANCH"
                        raise bad_request(
                            f"远端任务 {pipeline.pipeline_id} 未声明代码版本参数"
                            f"（期望：{' / '.join(expected_keys)}，实际声明：{declared_desc}），"
                            f"无法确保按所选分支「{branch}」检出代码。"
                            f"请在 Jenkins Job 中开启「参数化构建过程」并添加参数 {branch_placeholder}"
                            f"（在源码管理分支配置中引用 ${{{branch_placeholder}}}），或在自动化项目中调整参数映射。",
                        )
                result = provider.trigger_run(pipeline.pipeline_id, params)
        except ProviderError as exc:
            # 明确的认证失败、工具缺失或工具返回错误：记录失败历史供追溯，同时向调用方返回错误。
            safe_error = self._sanitize_error(config, str(exc))
            execution.status = "FAILED"
            execution.dispatch_state = "FAILED"
            execution.external_status = "TOOL_ERROR" if exc.is_tool_error else "DISPATCH_ERROR"
            execution.error_message = safe_error[:500]
            execution.finished_at = datetime.now()
            execution.sync_stopped = True
            execution.notify_status = "SKIPPED"
            self._remember_idempotency(db, project.id, body.idempotency_key, fingerprint, execution.id)
            db.commit()
            raise bad_request(safe_error) from exc

        if result.uncertain:
            # 触发超时或缺少可追踪的队列/构建标识：标记为「待核对」，绝不自动重发，也不拉取最新构建。
            execution.status = "UNVERIFIED"
            execution.dispatch_state = "UNVERIFIED"
            execution.sync_stopped = True
            execution.external_status = (result.external_status or "UNVERIFIED")[:40]
            execution.external_run_url = (result.run_url or "")[:1000]
            execution.error_message = self._sanitize_error(config, result.error_message or "触发结果待核对")[:500]
            execution.notify_status = "SKIPPED"
        else:
            execution.pipeline_run_id = result.external_run_id
            execution.mcp_queue_id = result.queue_id
            execution.mcp_build_number = result.build_number
            execution.dispatch_state = "CONFIRMED"
            execution.external_run_url = (result.run_url or "")[:1000]
            execution.status = result.status
            execution.external_status = (result.external_status or result.status)[:40]
            execution.started_at = result.started_at
            execution.finished_at = result.finished_at
            execution.duration_ms = result.duration_ms

        self._remember_idempotency(db, project.id, body.idempotency_key, fingerprint, execution.id)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raced = self._existing_idempotent_execution(db, project.id, body.idempotency_key, fingerprint)
            if raced is not None:
                return self._execution_response(db, raced)
            raise
        db.refresh(execution)
        return self._execution_response(db, execution)

    def list_local_profiles(self, db: Session, project_id: int, actor: User, peer: str):
        """仅返回可执行项目下分配给本机账号的配置选项。"""
        require_writable_project(db, project_id, actor)
        return list(local_runner.profiles(project_id, actor, peer).values())

    def get_local_version(self, db: Session, project_id: int, actor: User, peer: str, name: str):
        """预览当前检出版本，运行时再次核对。"""
        require_writable_project(db, project_id, actor)
        profile = local_runner.get_profile(project_id, actor, peer, name)
        version, _ = local_runner.inspect_worktree(local_runner.working_directory(profile))
        return version

    def trigger_local(
        self, db: Session, automation_project_id: int, body: LocalExecutionTrigger, actor: User, peer: str,
    ) -> ExecutionResponse:
        """由本机开发后端运行管理员配置的脚本，使用已有幂等收据和执行记录。"""
        project = self._automation_for(db, automation_project_id, actor, write=True)
        profile = local_runner.get_profile(project.project_id, actor, peer, body.profile)
        if not project.enabled:
            raise bad_request("自动化项目已停用")
        if body.environment_name and body.environment_name not in profile.environments:
            raise bad_request("所选环境不在本机执行配置中")

        fingerprint = _sha(body.model_dump_json(exclude={"idempotency_key"}).encode())
        existing = self._existing_idempotent_execution(db, project.id, body.idempotency_key, fingerprint)
        if existing is not None:
            return self._execution_response(db, existing)

        root = local_runner.working_directory(profile)
        version, status = local_runner.inspect_worktree(root)
        if (version.branch, version.commit_sha) != (body.branch, body.commit_sha):
            raise conflict("本机分支或提交在预览后发生变化，请刷新代码版本后再运行")
        script_arg, snapshot = local_runner.prepare_script(profile, root, body.script, status)
        started = datetime.now()
        execution = AutomationExecution(
            project_id=project.project_id, automation_project_id=project.id,
            provider_type="LOCAL", external_pipeline_id=profile.name, sync_stopped=True,
            status="RUNNING", dispatch_state="CONFIRMED", notify_status="SKIPPED",
            branch=version.branch, git_commit=version.commit_sha, actual_commit_sha=version.commit_sha,
            expected_commit_sha=body.commit_sha, commit_match_status="MATCHED",
            environment_name=body.environment_name, test_scope=body.script,
            run_params=snapshot.model_dump(), started_at=started,
            timeout_at=started + timedelta(seconds=profile.timeout_seconds), created_by=actor.id,
        )
        db.add(execution)
        db.flush()
        self._remember_idempotency(db, project.id, body.idempotency_key, fingerprint, execution.id)
        # 先提交收据再启动子进程，重复提交只读取已有记录，且脚本执行期间不持有数据库连接。
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raced = self._existing_idempotent_execution(db, automation_project_id, body.idempotency_key, fingerprint)
            if raced is not None:
                return self._execution_response(db, raced)
            raise
        try:
            exit_code, output, truncated, timed_out = local_runner.execute(profile, root, script_arg, body.environment_name)
            snapshot.exit_code = exit_code
            snapshot.log_truncated = truncated
            # 执行器已经按字节保留尾部，此处仅脱敏，以免丢失最终失败信息。
            execution.log_excerpt = _redact(output, limit=None)
            execution.status = "TIMEOUT" if timed_out else ("SUCCESS" if exit_code == 0 else "FAILED")
            if timed_out:
                execution.error_message = "本机脚本执行超时，已终止进程组"
        except (OSError, ValueError):
            execution.status = "FAILED"
            execution.error_message = "本机脚本进程启动或日志读取失败，请检查本机执行配置"
        execution.run_params = snapshot.model_dump()
        execution.finished_at = datetime.now()
        execution.duration_ms = int((execution.finished_at - started).total_seconds() * 1000)
        # 退出码和日志与终态同一事务写入，历史页只显示真实结果。
        db.commit()
        return self._execution_response(db, execution)

    def list_executions(
        self, db: Session, project_id: int, actor: User, *, page: int, page_size: int,
        automation_project_id: int | None, status: str | None, branch: str | None,
        environment_name: str | None, started_from: datetime | None, started_to: datetime | None,
        provider_type: str | None = None, pipeline_id: str | None = None,
    ) -> ExecutionListResponse:
        """按项目、状态、平台、分支、环境和时间筛选执行历史（包含历史云效 Flow / Dagu 记录）。"""
        get_project_or_404(db, project_id, actor)
        query = db.query(AutomationExecution).filter_by(project_id=project_id)
        if automation_project_id is not None:
            query = query.filter_by(automation_project_id=automation_project_id)
        if status:
            query = query.filter_by(status=status)
        if branch:
            query = query.filter(AutomationExecution.branch == branch)
        if environment_name:
            query = query.filter(AutomationExecution.environment_name == environment_name)
        if provider_type:
            query = query.filter(AutomationExecution.provider_type == provider_type.upper())
        if pipeline_id:
            query = query.filter(AutomationExecution.external_pipeline_id == pipeline_id)
        if started_from is not None:
            query = query.filter(AutomationExecution.created_at >= started_from)
        if started_to is not None:
            query = query.filter(AutomationExecution.created_at <= started_to)
        query = query.order_by(AutomationExecution.id.desc())
        page_data = paginate(query, page, page_size)
        return ExecutionListResponse(
            items=[self._execution_response(db, row) for row in page_data["items"]],
            total=page_data["total"], page=page_data["page"], page_size=page_data["page_size"],
        )

    def get_execution(self, db: Session, execution_id: int, actor: User) -> ExecutionResponse:
        """读取单次执行详情（历史记录完全可读）。不可见项目统一返 404。"""
        row = self._execution_for(db, execution_id, actor, write=False)
        return self._execution_response(db, row)

    def get_console_log(self, db: Session, execution_id: int, actor: User) -> ConsoleLogResponse:
        """读取执行日志；历史记录只读本地摘要，MCP 构建按实例暴露的日志工具拉取。"""
        row = self._execution_for(db, execution_id, actor, write=False)
        content = row.log_excerpt or ""
        if row.provider_type == "LOCAL":
            return ConsoleLogResponse(
                execution_id=row.id, content=content, truncated=bool((row.run_params or {}).get("log_truncated")),
            )
        extra_secrets: tuple[str, ...] = ()
        if row.provider_type == "MCP" and (row.mcp_build_number or (row.pipeline_run_id or "").startswith("build:")):
            config, resource_id = self._execution_provider_args(db, row)
            self._assert_outbound_allowed(db, config)
            raw_secret = decrypt_secret(config.mcp_secret_encrypted) or ""
            extra_secrets = (raw_secret,) if raw_secret else ()
            try:
                with self._provider_session(config) as provider:
                    fetched = provider.get_log(
                        resource_id,
                        row.pipeline_run_id,
                        build_number=row.mcp_build_number,
                        max_bytes=200_000,
                    )
                    if fetched is not None:
                        content = fetched
            except ProviderError as exc:
                raise bad_request(self._sanitize_error(config, str(exc))) from exc
        safe = _redact(content, extra_secrets)
        return ConsoleLogResponse(
            execution_id=row.id,
            content=safe,
            truncated=len(content.encode("utf-8", errors="replace")) >= 200_000,
        )

    def cancel(self, db: Session, execution_id: int, actor: User) -> ExecutionResponse:
        """按 MCP 连接实际暴露的取消工具停止构建；旧平台与待核对记录不可取消。"""
        row = self._execution_for(db, execution_id, actor, write=True)
        if row.provider_type != "MCP":
            raise bad_request("历史执行记录只读，不能取消")
        if row.status == "UNVERIFIED":
            raise bad_request("待核对的执行缺少可追踪构建标识，请到外部平台核对处理")
        if row.status in TERMINAL_STATUSES:
            return self._execution_response(db, row)
        if row.status not in {"PENDING", "RUNNING"}:
            raise bad_request("当前状态不能取消")

        config, resource_id = self._execution_provider_args(db, row)
        self._assert_outbound_allowed(db, config)
        try:
            with self._provider_session(config) as provider:
                stopped = provider.stop_run(
                    resource_id,
                    row.pipeline_run_id,
                    queue_id=row.mcp_queue_id,
                    build_number=row.mcp_build_number,
                )
        except ProviderError as exc:
            raise bad_request(self._sanitize_error(config, str(exc))) from exc
        if not stopped:
            raise bad_request("远端 MCP 服务未确认取消构建")

        self._transition(row, "CANCELLED")
        row.external_status = "CANCELLED"
        row.stop_reason = "CANCELLED"
        row.stop_requested_at = None
        row.sync_stopped = True
        db.commit()
        self._notify(db, row.id)
        db.refresh(row)
        return self._execution_response(db, row)

    def sync_execution(self, db: Session, execution_id: int, actor: User) -> ExecutionResponse:
        """立即通过 MCP 同步本次构建状态；历史旧平台记录和待核对记录不触发外部同步。"""
        row = self._execution_for(db, execution_id, actor, write=True)
        if row.provider_type != "MCP" or row.sync_stopped:
            raise bad_request("该执行已停止同步或属于已下线历史平台，不能同步")
        if row.status == "UNVERIFIED":
            raise bad_request("该执行状态为待核对，缺少可追踪标识，不能自动同步")
        self._sync_one(db, row.id, force=True)
        db.refresh(row)
        return self._execution_response(db, row)

    # ---------------------------------------------------------------- 后台轮询（仅跟踪活跃 MCP 构建）

    def poll(self, db: Session) -> None:
        """仅跟踪活跃的 MCP 构建从队列到终态；绝不轮询或投递已下线平台和待核对记录。"""
        active = (
            db.query(AutomationExecution.id)
            .filter(AutomationExecution.provider_type == "MCP")
            .filter(AutomationExecution.sync_stopped.is_(False))
            .filter(AutomationExecution.dispatch_state == "CONFIRMED")
            .filter(AutomationExecution.status.in_(["PENDING", "RUNNING"]))
            .filter(or_(
                AutomationExecution.mcp_queue_id.isnot(None),
                AutomationExecution.mcp_build_number.isnot(None),
                AutomationExecution.pipeline_run_id.isnot(None),
            ))
            .filter(or_(
                AutomationExecution.last_sync_at.is_(None),
                AutomationExecution.last_sync_at <= datetime.now() - timedelta(seconds=15),
            ))
            .order_by(AutomationExecution.last_sync_at.asc().nullsfirst())
            .limit(20)
            .all()
        )
        for (execution_id,) in active:
            try:
                self._sync_one(db, execution_id)
            except Exception:  # noqa: BLE001 — 单条同步失败不能阻断其余执行。
                logger.warning("同步 MCP 构建状态失败 execution=%s", execution_id)
                db.rollback()

        waiting = (
            db.query(AutomationExecution.id)
            .filter(AutomationExecution.provider_type == "MCP")
            .filter(AutomationExecution.status.in_(list(TERMINAL_STATUSES)))
            .filter(AutomationExecution.notify_status.in_(["WAITING", "FAILED", "SENDING"]))
            .limit(20)
            .all()
        )
        for (execution_id,) in waiting:
            self._notify(db, execution_id)

    def _sync_one(self, db: Session, execution_id: int, *, force: bool = False) -> None:
        """同步单次 MCP 构建：按本次提交的 queue_id / build_number 精确跟踪到终态。"""
        execution = (
            db.query(AutomationExecution).filter_by(id=execution_id)
            .with_for_update(skip_locked=True).one_or_none()
        )
        if execution is None:
            return
        if execution.provider_type != "MCP" or execution.sync_stopped or execution.dispatch_state != "CONFIRMED":
            db.rollback()
            return
        if execution.status in TERMINAL_STATUSES or execution.status == "UNVERIFIED":
            db.rollback()
            return
        now = datetime.now()
        if not force and execution.last_sync_at and execution.last_sync_at > now - timedelta(seconds=15):
            db.rollback()
            return
        if not execution.mcp_queue_id and not execution.mcp_build_number and not execution.pipeline_run_id:
            db.rollback()
            return
        if execution.timeout_at and execution.timeout_at <= now:
            self._transition(execution, "TIMEOUT")
            execution.stop_reason = "TIMEOUT"
            execution.external_status = "TIMEOUT"
            execution.error_message = "执行超时"
            execution.sync_stopped = True
            execution.last_sync_at = now
            db.commit()
            self._notify(db, execution.id)
            return

        config, resource_id = self._execution_provider_args(db, execution)
        try:
            self._assert_outbound_allowed(db, config)
        except Exception as exc:
            execution.error_message = self._sanitize_error(config, str(exc))[:500]
            execution.last_sync_at = now
            db.commit()
            return

        execution.last_sync_at = now
        db.commit()
        try:
            with self._provider_session(config) as provider:
                result = provider.get_run(
                    resource_id,
                    execution.pipeline_run_id,
                    queue_id=execution.mcp_queue_id,
                    build_number=execution.mcp_build_number,
                )
        except ProviderError as exc:
            execution = db.get(AutomationExecution, execution_id)
            if execution is not None:
                execution.error_message = self._sanitize_error(config, str(exc))[:500]
                execution.last_sync_at = datetime.now()
                db.commit()
            return

        execution = db.get(AutomationExecution, execution_id)
        if execution is None:
            return
        project = db.get(AutomationProject, execution.automation_project_id)
        checkout_cfg = CheckoutParamConfig(**((project.checkout_param_config if project else None) or {}))
        # 并发构建防串单核对：若远端构建返回了本次运行标识参数且与本记录不一致，立即中止关联。
        if execution.platform_run_token and checkout_cfg.run_id_param and result.build_parameters:
            returned_token = result.build_parameters.get(checkout_cfg.run_id_param, "").strip()
            if returned_token and returned_token != execution.platform_run_token:
                execution.status = "UNVERIFIED"
                execution.dispatch_state = "UNVERIFIED"
                execution.sync_stopped = True
                execution.external_status = "RUN_TOKEN_MISMATCH"
                execution.error_message = (
                    "远端构建携带的运行标识与本次记录不匹配，已停止自动关联，请到 Jenkins 核对并发构建"
                )
                execution.last_sync_at = datetime.now()
                db.commit()
                return

        if result.queue_id and not execution.mcp_queue_id:
            execution.mcp_queue_id = result.queue_id
        if result.build_number:
            execution.mcp_build_number = result.build_number
            execution.pipeline_run_id = f"build:{result.build_number}"
        elif result.external_run_id and not execution.pipeline_run_id:
            execution.pipeline_run_id = result.external_run_id

        # 回写本次构建实际检出的提交 SHA，并与触发前解析的目标提交核对。
        if result.actual_commit_sha:
            actual_sha = result.actual_commit_sha[:64]
            execution.actual_commit_sha = actual_sha
            execution.git_commit = actual_sha
            if execution.expected_commit_sha:
                if _commits_match(execution.expected_commit_sha, actual_sha):
                    execution.commit_match_status = "MATCHED"
                    execution.checkout_warning = ""
                else:
                    execution.commit_match_status = "MISMATCH"
                    execution.checkout_warning = (
                        f"实际检出提交（{actual_sha[:10]}）与触发时解析的目标提交"
                        f"（{execution.expected_commit_sha[:10]}）不一致，请检查 Jenkins Job 的源码管理分支配置"
                    )
            else:
                execution.commit_match_status = "UNKNOWN"
        elif result.status in TERMINAL_STATUSES and not execution.actual_commit_sha:
            execution.commit_match_status = "UNREPORTED"
            if execution.expected_commit_sha:
                execution.checkout_warning = (
                    "本次构建未回传实际检出的提交 SHA（显示为「未回传」），请检查 Jenkins Git 构建信息插件配置"
                )

        execution.external_status = (result.external_status or result.status)[:40]
        if execution.started_at is None and result.started_at is not None:
            execution.started_at = result.started_at
        if result.duration_ms is not None:
            execution.duration_ms = result.duration_ms
        if result.run_url:
            execution.external_run_url = result.run_url[:1000]
        if result.error_message:
            execution.error_message = self._sanitize_error(config, result.error_message)[:500]
        elif result.status in {"RUNNING", "SUCCESS"}:
            execution.error_message = ""
        if result.finished_at is not None:
            execution.finished_at = result.finished_at
        execution.last_sync_at = datetime.now()

        self._transition(execution, result.status)
        if execution.status in TERMINAL_STATUSES:
            execution.sync_stopped = True
            execution.finished_at = execution.finished_at or datetime.now()
        db.commit()
        if execution.status in TERMINAL_STATUSES:
            self._notify(db, execution.id)

    # ---------------------------------------------------------------- 历史 Allure 报告（完整保留）

    def list_reports(
        self, db: Session, project_id: int, actor: User, *, page: int, page_size: int,
        automation_project_id: int | None, environment_name: str | None, branch: str | None,
        started_from: datetime | None, started_to: datetime | None,
    ) -> ReportListResponse:
        """列出 Allure 报告元数据。"""
        get_project_or_404(db, project_id, actor)
        query = db.query(AutomationReport).filter_by(project_id=project_id)
        if automation_project_id is not None:
            query = query.filter_by(automation_project_id=automation_project_id)
        if any(value is not None and value != "" for value in (environment_name, branch, started_from, started_to)):
            query = query.join(AutomationExecution, AutomationExecution.id == AutomationReport.execution_id)
            if environment_name:
                query = query.filter(AutomationExecution.environment_name == environment_name)
            if branch:
                query = query.filter(AutomationExecution.branch == branch)
            if started_from is not None:
                query = query.filter(AutomationReport.created_at >= started_from)
            if started_to is not None:
                query = query.filter(AutomationReport.created_at <= started_to)
        query = query.order_by(AutomationReport.id.desc())
        page_data = paginate(query, page, page_size)
        return ReportListResponse(
            items=[self._report_response(db, row) for row in page_data["items"]],
            total=page_data["total"], page=page_data["page"], page_size=page_data["page_size"],
        )

    def get_report(self, db: Session, report_id: int, actor: User) -> ReportResponse:
        """读取报告统计。文件内容走独立的授权地址。"""
        report = self._report_for(db, report_id, actor)
        return self._report_response(db, report)

    def compare_reports(
        self, db: Session, left_id: int, right_id: int, actor: User,
    ) -> ReportCompareResponse:
        """对比两次执行的用例统计。两次报告必须属于同一业务项目。"""
        left = self._report_for(db, left_id, actor)
        right = self._report_for(db, right_id, actor)
        if left.project_id != right.project_id:
            raise not_found("报告不存在")
        left_body = self._report_response(db, left)
        right_body = self._report_response(db, right)
        fields = ("total_cases", "passed_cases", "failed_cases", "broken_cases", "skipped_cases", "pass_rate")
        delta = {field: getattr(right_body, field) - getattr(left_body, field) for field in fields}
        return ReportCompareResponse(left=left_body, right=right_body, delta=delta)

    def issue_grant(self, db: Session, report_id: int, actor: User) -> ReportGrantResponse:
        """签发两小时有效的报告文件凭据。凭据只授权这一份报告的静态文件。"""
        report = self._report_for(db, report_id, actor)
        raw = secrets.token_urlsafe(32)
        db.query(AutomationReportGrant).filter(
            AutomationReportGrant.report_id == report.id,
            AutomationReportGrant.expires_at < datetime.now(),
        ).delete(synchronize_session=False)
        expires_at = datetime.now() + timedelta(hours=2)
        db.add(AutomationReportGrant(
            report_id=report.id,
            user_id=actor.id,
            token_hash=_sha(raw.encode("utf-8")),
            expires_at=expires_at,
        ))
        db.commit()
        return ReportGrantResponse(
            token=raw,
            expires_at=expires_at,
            index_url=f"/api/v1/automation-reports/{report.id}/content/{raw}/index.html",
        )

    def open_report_file(self, db: Session, report_id: int, token: str, file_path: str):
        """校验报告凭据和项目权限后定位文件。"""
        grant = db.query(AutomationReportGrant).filter_by(
            report_id=report_id, token_hash=_sha(token.encode("utf-8")),
        ).first()
        if grant is None or grant.expires_at < datetime.now():
            raise not_found("报告文件不存在")
        user = db.get(User, grant.user_id)
        report = db.get(AutomationReport, report_id)
        if user is None or report is None or report.status != "READY":
            raise not_found("报告文件不存在")
        get_project_or_404(db, report.project_id, user)
        return storage.resolve_report_file(report.storage_dir, file_path)

    def report_archive(self, db: Session, report_id: int, actor: User):
        """定位报告压缩包，供已登录且有项目权限的用户下载。"""
        report = self._report_for(db, report_id, actor)
        artifact = db.query(AutomationArtifact).filter_by(report_id=report.id, kind="ALLURE_HTML_ZIP").first()
        if artifact is None:
            raise not_found("报告压缩包不存在")
        path = (storage.report_root() / artifact.relative_path).resolve()
        if not path.is_relative_to(storage.report_root()) or not path.is_file():
            raise not_found("报告压缩包不存在")
        return path

    def trend(
        self, db: Session, project_id: int, actor: User, *, automation_project_id: int | None,
        environment_name: str | None, branch: str | None,
    ) -> list[ReportResponse]:
        """返回用于趋势展示的历史报告，按时间正序。"""
        listed = self.list_reports(
            db, project_id, actor, page=1, page_size=100,
            automation_project_id=automation_project_id, environment_name=environment_name,
            branch=branch, started_from=None, started_to=None,
        )
        return list(reversed(listed.items))

    # ---------------------------------------------------------------- 内部工具

    def _assert_outbound_allowed(self, db: Session, config: AutomationIntegrationConfig) -> None:
        """沿用项目出站白名单策略，使获授权的个人或公司内网 MCP 地址可达，未授权地址明确拒绝。"""
        endpoint = (config.mcp_endpoint or "").strip()
        if not endpoint:
            raise bad_request("MCP 连接地址未配置")
        try:
            decision = resolve_project_outbound_target(db, endpoint, config.project_id)
        except ValueError as exc:
            raise bad_request("MCP 地址端口不合法") from exc
        if decision.rejection_message:
            raise bad_request(f"MCP 地址未获项目出站授权（{decision.rejection_message}），请先在项目出站白名单中添加该地址")

    def _sanitize_error(self, config: AutomationIntegrationConfig, message: str) -> str:
        """从错误信息中剔除当前连接的密文解密值及通用密钥片段。"""
        raw_secret = decrypt_secret(config.mcp_secret_encrypted) or ""
        return _redact(message, (raw_secret,) if raw_secret else ())[:500]

    def _request_fingerprint(self, body: ExecutionTrigger, project: AutomationProject, pipeline_id: str) -> str:
        """用实际会执行的参数计算摘要，相同幂等键配不同参数时拒绝合并。"""
        payload = {
            "pipeline_id": pipeline_id,
            "branch": (body.branch if body.branch is not None else project.default_branch).strip(),
            "environment_name": (body.environment_name if body.environment_name is not None else project.default_environment).strip(),
            "pytest_args": (body.pytest_args if body.pytest_args is not None else project.pytest_args).strip(),
            "test_tags": (body.test_tags if body.test_tags is not None else project.test_tags).strip(),
            "test_scope": (body.test_scope if body.test_scope is not None else project.test_scope).strip(),
            "extra_params": self._public_params(body.extra_params),
        }
        return _sha(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8"))

    def _existing_idempotent_execution(
        self, db: Session, automation_project_id: int, idempotency_key: str | None, fingerprint: str,
    ) -> AutomationExecution | None:
        """相同幂等键返回已有执行；参数不一致时拒绝，避免重复投递或错误合并。"""
        if not idempotency_key:
            return None
        receipt = db.query(AutomationExecutionIdempotency).filter_by(
            automation_project_id=automation_project_id, idempotency_key=idempotency_key,
        ).first()
        if receipt is None:
            return None
        execution = db.get(AutomationExecution, receipt.execution_id)
        if execution is None:
            return None
        if receipt.expires_at < datetime.now() and execution.status in TERMINAL_STATUSES:
            db.delete(receipt)
            db.flush()
            return None
        if receipt.request_fingerprint != fingerprint:
            raise conflict("相同幂等键对应的执行参数不一致")
        return execution

    def _remember_idempotency(
        self, db: Session, automation_project_id: int, idempotency_key: str | None,
        fingerprint: str, execution_id: int,
    ) -> None:
        """记录本次请求的幂等收据。"""
        if not idempotency_key:
            return
        db.add(AutomationExecutionIdempotency(
            automation_project_id=automation_project_id,
            idempotency_key=idempotency_key,
            request_fingerprint=fingerprint,
            execution_id=execution_id,
            expires_at=datetime.now() + _IDEMPOTENCY_TTL,
        ))

    def _purge_expired_idempotency(self, db: Session) -> None:
        """只清理已经结束的过期幂等记录。"""
        stale = (
            db.query(AutomationExecutionIdempotency.id)
            .join(AutomationExecution, AutomationExecution.id == AutomationExecutionIdempotency.execution_id)
            .filter(AutomationExecutionIdempotency.expires_at < datetime.now())
            .filter(AutomationExecution.status.in_(list(TERMINAL_STATUSES)))
            .limit(100)
            .all()
        )
        if not stale:
            return
        db.query(AutomationExecutionIdempotency).filter(
            AutomationExecutionIdempotency.id.in_([row.id for row in stale]),
        ).delete(synchronize_session=False)

    def _execution_params(
        self,
        project: AutomationProject,
        pipeline: AutomationPipeline,
        execution: AutomationExecution,
        extra_params: dict[str, str] | None = None,
        *,
        checkout_cfg: CheckoutParamConfig | None = None,
    ) -> dict[str, Any]:
        """构造传递给参数化构建的非敏感参数字典（含代码仓库/分支/提交/运行标识映射）。"""
        variables = self._public_params(project.pipeline_params)
        variables.update(self._public_params(pipeline.extra_params))
        variables.update(self._public_params(extra_params))
        cfg = checkout_cfg or CheckoutParamConfig(**(project.checkout_param_config or {}))
        return {
            "branch": execution.branch,
            "expected_commit_sha": execution.expected_commit_sha,
            "repository_url": execution.repository_url,
            "platform_run_token": execution.platform_run_token or "",
            "checkout_param_config": cfg.model_dump(),
            "environment_name": execution.environment_name,
            "pytest_args": execution.pytest_args,
            "test_tags": execution.test_tags,
            "test_scope": execution.test_scope,
            "execution_id": str(execution.id),
            "automation_project_id": str(project.id),
            "variables": variables,
        }

    def _provider(self, config: AutomationIntegrationConfig) -> AutomationProvider:
        """按配置选择 Provider。"""
        return provider_factory.get(config.provider_type, config)

    @contextmanager
    def _provider_session(self, config: AutomationIntegrationConfig) -> Iterator[AutomationProvider]:
        """管理 Provider HTTP 客户端生命周期。"""
        provider = self._provider(config)
        try:
            yield provider
        finally:
            close = getattr(provider, "close", None)
            if callable(close):
                close()

    def _execution_provider_args(self, db: Session, execution: AutomationExecution):
        """取出调用 Provider 所需的连接配置与远端 Job 标识。"""
        config_id = execution.integration_config_id
        if config_id is None:
            project = db.get(AutomationProject, execution.automation_project_id)
            if project is None:
                raise not_found("自动化项目不存在")
            config_id = project.integration_config_id
        config = (
            db.query(AutomationIntegrationConfig).execution_options(include_deleted=True)
            .filter(AutomationIntegrationConfig.id == config_id).first()
        )
        if config is None:
            raise not_found("接入配置不存在")
        return config, execution.external_pipeline_id

    def _notify(self, db: Session, execution_id: int) -> None:
        """终态后按项目通知策略发送飞书卡片，已发送的执行不会重复发送。"""
        execution = (
            db.query(AutomationExecution).filter_by(id=execution_id).with_for_update().one_or_none()
        )
        if execution is None or execution.notify_status in {"SENT", "SKIPPED"}:
            db.commit()
            return
        if execution.notify_attempts >= 3 and execution.notify_status == "FAILED":
            db.commit()
            return
        project = db.get(AutomationProject, execution.automation_project_id)
        report = db.query(AutomationReport).filter_by(execution_id=execution.id, status="READY").first()
        if project is None or project.notify_condition == "NEVER":
            execution.notify_status = "SKIPPED"
            db.commit()
            return
        if project.notify_condition == "ONLY_FAILED" and execution.status not in {"FAILED", "TIMEOUT"}:
            execution.notify_status = "SKIPPED"
            db.commit()
            return
        channel = self._channel_for(db, project, execution.project_id)
        if channel is None:
            execution.notify_status = "SKIPPED"
            db.commit()
            return
        execution.notify_status = "SENDING"
        execution.notify_attempts += 1
        card = build_automation_card(
            project_name=project.name,
            status=execution.status,
            branch=execution.branch,
            environment_name=execution.environment_name,
            total=report.total_cases if report else 0,
            passed=report.passed_cases if report else 0,
            failed=report.failed_cases if report else 0,
            skipped=report.skipped_cases if report else 0,
            broken=report.broken_cases if report else 0,
            pass_rate=f"{float(report.pass_rate) if report else 0:.2f}",
            duration_ms=report.duration_ms if report and report.duration_ms is not None else execution.duration_ms,
            started_at=execution.started_at.strftime("%Y-%m-%d %H:%M:%S") if execution.started_at else "",
            report_id=report.id if report else None,
            report_ready=report is not None,
        )
        db.commit()
        record = self._feishu.send_card(db, channel, None, card, actor_id=execution.created_by)
        execution.notify_status = "SENT" if record.status == "SUCCESS" else "FAILED"
        db.commit()

    def _transition(self, execution: AutomationExecution, new_status: str) -> None:
        """保护终态不被运行中状态覆盖。"""
        if execution.status in TERMINAL_STATUSES:
            return
        execution.status = new_status
        if new_status in TERMINAL_STATUSES and execution.finished_at is None:
            execution.finished_at = datetime.now()

    def _config_for_write(self, db: Session, config_id: int, actor: User) -> AutomationIntegrationConfig:
        """校验项目写权限后读取接入配置；跨项目越权统一返 404。"""
        row = db.get(AutomationIntegrationConfig, config_id)
        if row is None:
            raise not_found("接入配置不存在")
        require_writable_project(db, row.project_id, actor)
        return row

    def _config_for_read(self, db: Session, config_id: int, actor: User) -> AutomationIntegrationConfig:
        """校验项目读权限后读取接入配置；跨项目越权统一返 404。"""
        row = db.get(AutomationIntegrationConfig, config_id)
        if row is None:
            raise not_found("接入配置不存在")
        get_project_or_404(db, row.project_id, actor)
        return row

    def _owned_mcp_config(self, db: Session, project_id: int, config_id: int) -> AutomationIntegrationConfig:
        """校验连接属于当前业务项目且为 MCP 类型，禁止跨项目猜测 ID 或绑定已下线连接。"""
        config = db.get(AutomationIntegrationConfig, config_id)
        if config is None or config.project_id != project_id:
            raise not_found("接入配置不存在")
        if config.provider_type != "MCP":
            raise bad_request("旧执行平台连接已归档停用，请选择有效的流水线 MCP 连接")
        return config

    def _automation_for(self, db: Session, automation_project_id: int, actor: User, *, write: bool) -> AutomationProject:
        """按项目可见性读取自动化项目。"""
        row = db.get(AutomationProject, automation_project_id)
        if row is None:
            raise not_found("自动化项目不存在")
        if write:
            require_writable_project(db, row.project_id, actor)
        else:
            get_project_or_404(db, row.project_id, actor)
        return row

    def _execution_for(self, db: Session, execution_id: int, actor: User, *, write: bool) -> AutomationExecution:
        """按项目可见性读取执行记录。"""
        row = db.get(AutomationExecution, execution_id)
        if row is None:
            raise not_found("执行记录不存在")
        if write:
            require_writable_project(db, row.project_id, actor)
        else:
            get_project_or_404(db, row.project_id, actor)
        return row

    def _report_for(self, db: Session, report_id: int, actor: User) -> AutomationReport:
        """按项目可见性读取历史报告。"""
        row = db.get(AutomationReport, report_id)
        if row is None:
            raise not_found("报告不存在")
        get_project_or_404(db, row.project_id, actor)
        return row

    def _default_pipeline(self, db: Session, project: AutomationProject) -> AutomationPipeline:
        """读取默认流水线绑定。"""
        pipeline = (
            db.query(AutomationPipeline)
            .filter_by(automation_project_id=project.id, is_default=True)
            .order_by(AutomationPipeline.id.asc())
            .first()
        )
        if pipeline is None:
            raise not_found("流水线绑定不存在")
        return pipeline

    def _pipeline_for_trigger(self, db: Session, project: AutomationProject, pipeline_id: str | None) -> AutomationPipeline:
        """手动触发时允许在该项目已绑定的流水线中选择。"""
        if not pipeline_id:
            return self._default_pipeline(db, project)
        pipeline = db.query(AutomationPipeline).filter_by(
            automation_project_id=project.id, pipeline_id=pipeline_id,
        ).first()
        if pipeline is None:
            raise not_found("流水线绑定不存在")
        return pipeline

    def _ensure_channel(self, db: Session, project_id: int, channel_id: int | None) -> None:
        """通知渠道必须属于当前业务项目。"""
        if channel_id is None:
            return
        channel = db.get(NotificationChannel, channel_id)
        if channel is None or channel.project_id != project_id:
            raise not_found("通知渠道不存在")

    def _channel_for(self, db: Session, project: AutomationProject, project_id: int) -> NotificationChannel | None:
        """优先使用项目指定渠道，否则使用该业务项目第一条启用的飞书渠道。"""
        if project.notification_channel_id:
            channel = db.get(NotificationChannel, project.notification_channel_id)
            if channel is not None and channel.enabled and channel.project_id == project_id:
                return channel
        return (
            db.query(NotificationChannel)
            .filter_by(project_id=project_id, channel_type="FEISHU_WEBHOOK", enabled=True)
            .order_by(NotificationChannel.id.asc())
            .first()
        )

    def _integration_response(self, row: AutomationIntegrationConfig) -> IntegrationResponse:
        """组装不含明文凭据的连接响应。"""
        return IntegrationResponse(
            id=row.id,
            project_id=row.project_id,
            name=row.name,
            provider_type=row.provider_type,
            enabled=row.enabled,
            mcp_endpoint=row.mcp_endpoint,
            mcp_auth_type=row.mcp_auth_type or "none",
            mcp_username=row.mcp_username,
            secret_configured=bool(row.mcp_secret_encrypted),
            mcp_server_profile=row.mcp_server_profile or "jenkins",
            mcp_tool_mapping=row.mcp_tool_mapping if isinstance(row.mcp_tool_mapping, dict) else {},
            connection_status=row.connection_status or ("archived" if row.provider_type != "MCP" else "unknown"),
            executable_ready=bool(row.executable_ready) if row.provider_type == "MCP" else False,
            discovered_tools=row.discovered_tools_json if isinstance(row.discovered_tools_json, list) else [],
            capabilities=row.capabilities_json if isinstance(row.capabilities_json, dict) else {},
            last_checked_at=row.last_checked_at,
            last_error=row.last_error,
            default_timeout_seconds=row.default_timeout_seconds,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    def _project_response(self, db: Session, row: AutomationProject) -> AutomationProjectResponse:
        """组装自动化项目响应与最近执行摘要。"""
        pipeline = db.query(AutomationPipeline).filter_by(automation_project_id=row.id, is_default=True).first()
        latest = (
            db.query(AutomationExecution).filter_by(automation_project_id=row.id)
            .order_by(AutomationExecution.id.desc()).first()
        )
        config_id = (pipeline.integration_config_id if pipeline and pipeline.integration_config_id else None) or row.integration_config_id
        config = (
            db.query(AutomationIntegrationConfig).execution_options(include_deleted=True)
            .filter(AutomationIntegrationConfig.id == config_id).first()
        )
        repo = (
            db.query(AutomationCodeRepository).execution_options(include_deleted=True)
            .filter(AutomationCodeRepository.id == row.code_repository_id).first()
            if row.code_repository_id
            else None
        )
        checkout_cfg = CheckoutParamConfig(**(row.checkout_param_config or {}))
        return AutomationProjectResponse(
            id=row.id,
            project_id=row.project_id,
            integration_config_id=config_id,
            integration_config_name=config.name if config else "",
            code_repository_id=row.code_repository_id,
            code_repository_name=repo.name if repo else "",
            code_repository_provider=repo.provider if repo else None,
            provider_type=config.provider_type if config else (row.legacy_provider_type or "LOCAL"),
            binding_status=row.binding_status or "BOUND",
            legacy_provider_type=row.legacy_provider_type,
            name=row.name,
            description=row.description,
            repository_url=row.repository_url or (repo.repository_url if repo else ""),
            repository_id=row.repository_id or (repo.repository_id if repo else ""),
            pipeline_id=pipeline.pipeline_id if pipeline else "",
            pipeline_name=pipeline.name if pipeline else "",
            default_branch=row.default_branch,
            default_environment=row.default_environment,
            pytest_args=row.pytest_args,
            test_tags=row.test_tags,
            test_scope=row.test_scope,
            pipeline_params=row.pipeline_params or {},
            checkout_param_config=checkout_cfg,
            timeout_seconds=row.timeout_seconds,
            notification_channel_id=row.notification_channel_id,
            notify_condition=row.notify_condition,
            enabled=row.enabled,
            last_status=latest.status if latest else None,
            last_execution_at=latest.created_at if latest else None,
            created_at=row.created_at,
        )

    def _execution_response(self, db: Session, row: AutomationExecution) -> ExecutionResponse:
        """组装执行记录响应（兼容历史记录与新的 MCP 构建记录）。"""
        project = db.get(AutomationProject, row.automation_project_id)
        report = db.query(AutomationReport).filter_by(execution_id=row.id).first()
        config = (
            db.query(AutomationIntegrationConfig).execution_options(include_deleted=True)
            .filter(AutomationIntegrationConfig.id == row.integration_config_id).first()
            if row.integration_config_id
            else None
        )
        is_local = row.provider_type == "LOCAL"
        missing_result = (
            is_local and row.status == "RUNNING" and row.timeout_at is not None
            and row.timeout_at + timedelta(seconds=15) < datetime.now()
        )
        return ExecutionResponse(
            id=row.id,
            project_id=row.project_id,
            automation_project_id=row.automation_project_id,
            automation_project_name=project.name if project else "",
            integration_config_id=row.integration_config_id,
            integration_config_name=config.name if config else "",
            code_repository_id=row.code_repository_id,
            repository_name=row.repository_name or "",
            repository_url=row.repository_url or (project.repository_url if project else ""),
            pipeline_id=row.external_pipeline_id,
            pipeline_run_id=row.pipeline_run_id,
            external_queue_id=row.mcp_queue_id,
            external_build_number=row.mcp_build_number,
            provider_type=row.provider_type,
            legacy_provider_type=row.legacy_provider_type,
            external_run_url=row.external_run_url,
            trigger_source=row.trigger_source,
            status="UNVERIFIED" if missing_result else row.status,
            dispatch_state=row.dispatch_state or "CONFIRMED",
            sync_stopped=bool(row.sync_stopped),
            branch=row.branch,
            environment_name=row.environment_name,
            pytest_args=row.pytest_args,
            test_tags=row.test_tags,
            test_scope=row.test_scope,
            git_commit=row.git_commit,
            expected_commit_sha=row.expected_commit_sha or "",
            actual_commit_sha=row.actual_commit_sha or "",
            commit_match_status=row.commit_match_status or "UNKNOWN",
            checkout_warning=row.checkout_warning or "",
            external_status=row.external_status,
            stop_requested=row.stop_requested_at is not None,
            stop_reason=row.stop_reason,
            log_excerpt="" if is_local else row.log_excerpt,
            error_message="本机进程未回传终态，请核对执行端" if missing_result else row.error_message,
            started_at=row.started_at,
            finished_at=row.finished_at,
            duration_ms=row.duration_ms,
            notify_status=row.notify_status,
            report_id=report.id if report else None,
            local_execution=row.run_params if is_local else None,
            created_at=row.created_at,
        )

    def _report_response(self, db: Session, row: AutomationReport) -> ReportResponse:
        """组装历史 Allure 报告响应（附带仓库、构建号与实际检出提交追溯信息）。"""
        execution = db.get(AutomationExecution, row.execution_id)
        project = db.get(AutomationProject, row.automation_project_id)
        return ReportResponse(
            id=row.id,
            execution_id=row.execution_id,
            project_id=row.project_id,
            automation_project_id=row.automation_project_id,
            automation_project_name=project.name if project else "",
            status=row.status,
            total_cases=row.total_cases,
            passed_cases=row.passed_cases,
            failed_cases=row.failed_cases,
            broken_cases=row.broken_cases,
            skipped_cases=row.skipped_cases,
            unknown_cases=row.unknown_cases,
            pass_rate=float(row.pass_rate),
            duration_ms=row.duration_ms,
            suite_summary=row.suite_summary or [],
            history_included=row.history_included,
            branch=execution.branch if execution else "",
            environment_name=execution.environment_name if execution else "",
            repository_name=execution.repository_name if execution else "",
            repository_url=(execution.repository_url if execution else "") or (project.repository_url if project else ""),
            git_commit=execution.git_commit if execution else "",
            expected_commit_sha=execution.expected_commit_sha if execution else "",
            actual_commit_sha=execution.actual_commit_sha if execution else "",
            commit_match_status=(execution.commit_match_status if execution else None) or "UNKNOWN",
            checkout_warning=execution.checkout_warning if execution else "",
            external_build_number=execution.mcp_build_number if execution else None,
            external_queue_id=execution.mcp_queue_id if execution else None,
            provider_type=execution.provider_type if execution else "LEGACY",
            external_run_url=execution.external_run_url if execution else "",
            generated_at=row.generated_at,
            created_at=row.created_at,
        )

    @staticmethod
    def _public_params(params: dict | None) -> dict[str, str]:
        """过滤掉名称像凭据的流水线变量，避免将密钥写入运行参数。"""
        if not isinstance(params, dict):
            return {}
        clean = {}
        for key, value in params.items():
            if _ENV_KEY.fullmatch(str(key)) and not _SECRET_KEY.search(str(key)):
                clean[str(key)] = str(value)[:500]
        return clean

    @staticmethod
    def _commit_unique(db: Session, message: str) -> None:
        """把唯一约束冲突转换成可理解的 409。"""
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise conflict(message) from exc
