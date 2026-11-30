"""项目级代码仓库接入服务（支持通用 Git HTTP 用户名/密码与云效 Codeup OpenAPI）。

负责项目侧「项目设置 → 项目集成 → 代码仓库」的 CRUD、连通校验、远端分支分页查询
以及触发测试前的分支存在性与提交 SHA 解析。
- 凭据（个人访问令牌或 Git HTTP 密码）使用 Fernet 加密落库，接口响应与错误日志绝不泄露明文。
- 当前提供只读仓库/分支查询与绑定能力；后续拉取代码与脚本修改复用本仓库配置与凭据。
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from datetime import datetime
from typing import Iterator
from urllib.parse import urlsplit

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.http.errors import bad_request, conflict, not_found
from app.core.http.pagination import paginate
from app.core.models.identity import User
from app.core.security.crypto import decrypt_secret, encrypt_secret
from app.features.automation_center.models.entities import AutomationCodeRepository
from app.features.automation_center.providers.codeup_client import (
    CodeupBranchInfo,
    CodeupClient,
    CodeupError,
)
from app.features.automation_center.providers.git_http_client import GitHttpClient
from app.features.automation_center.schemas import (
    CodeBranchItem,
    CodeBranchListResponse,
    CodeRepositoryCreate,
    CodeRepositoryListResponse,
    CodeRepositoryResponse,
    CodeRepositoryTestResponse,
    CodeRepositoryUpdate,
    _validate_http_url,
)
from app.platform.projects.services.access_service import get_project_or_404, require_writable_project

_PAT_RE = re.compile(r"pt-[A-Za-z0-9_*\-]{6,}")
_SECRET_RE = re.compile(r"(?i)(token|secret|password|authorization|x-yunxiao-token)\s*[:=]\s*\S+")


def _redact_codeup_error(message: str, token: str | None = None) -> str:
    """脱敏 Codeup 错误文本，确保个人访问令牌不会落库或返回给客户端。"""
    cleaned = message.replace("\x00", "")
    if token:
        cleaned = cleaned.replace(token, "***")
    cleaned = _PAT_RE.sub("pt-***", cleaned)
    cleaned = _SECRET_RE.sub(lambda m: f"{m.group(1)}=***", cleaned)
    return cleaned[:500]


class CodeRepositoryService:
    """项目级代码仓库绑定、只读校验与真实分支查询服务。"""

    def list_repositories(
        self, db: Session, project_id: int, actor: User, *, page: int, page_size: int,
    ) -> CodeRepositoryListResponse:
        """列出当前项目绑定的代码仓库（读权限 viewer+，跨项目统一返 404）。"""
        get_project_or_404(db, project_id, actor)
        query = db.query(AutomationCodeRepository).filter_by(project_id=project_id).order_by(
            AutomationCodeRepository.id.desc(),
        )
        page_data = paginate(query, page, page_size)
        return CodeRepositoryListResponse(
            items=[self._to_response(row) for row in page_data["items"]],
            total=page_data["total"],
            page=page_data["page"],
            page_size=page_data["page_size"],
        )

    def create_repository(
        self, db: Session, project_id: int, body: CodeRepositoryCreate, actor: User,
    ) -> CodeRepositoryResponse:
        """创建项目级代码仓库绑定；令牌或 Git 密码加密落库。"""
        require_writable_project(db, project_id, actor)
        raw_secret = body.access_token.strip() if body.access_token else ""
        row = AutomationCodeRepository(
            project_id=project_id,
            name=body.name.strip(),
            provider=body.provider,
            api_base_url=body.api_base_url.rstrip("/") if body.api_base_url else "",
            organization_id=body.organization_id.strip(),
            repository_id=body.repository_id.strip(),
            repository_url=body.repository_url.strip(),
            auth_username=body.auth_username.strip() if body.provider == "GIT_HTTP" else "",
            default_branch=body.default_branch.strip(),
            remote_default_branch=None,
            access_token_encrypted=encrypt_secret(raw_secret) if raw_secret else None,
            connection_status="unknown",
            enabled=body.enabled,
            created_by=actor.id,
        )
        db.add(row)
        self._commit_unique(db, "同名代码仓库已存在")
        db.refresh(row)
        return self._to_response(row)

    def update_repository(
        self, db: Session, repo_id: int, body: CodeRepositoryUpdate, actor: User,
    ) -> CodeRepositoryResponse:
        """更新代码仓库配置；access_token（令牌或 Git 密码）留空沿用原密文，连接参数变更后重置检测态。"""
        row = self._repo_for_write(db, repo_id, actor)
        new_token = body.access_token.strip() if isinstance(body.access_token, str) and body.access_token.strip() else None

        if row.provider == "GIT_HTTP":
            if body.repository_url is not None:
                if not body.repository_url:
                    raise bad_request("Git 仓库地址不能为空")
                try:
                    _validate_http_url(body.repository_url, "Git 仓库地址")
                except ValueError as exc:
                    raise bad_request(str(exc)) from exc
            next_username = "" if body.clear_credentials else (
                body.auth_username if body.auth_username is not None else (row.auth_username or "")
            )
            has_next_secret = False if body.clear_credentials else bool(new_token or row.access_token_encrypted)
            if bool(next_username) != has_next_secret:
                raise bad_request("Git HTTP 认证需同时填写用户名和密码；公开仓库请勾选清除凭据")

        connection_changed = (
            (body.api_base_url is not None and body.api_base_url.rstrip("/") != row.api_base_url)
            or (body.organization_id is not None and body.organization_id != row.organization_id)
            or (body.repository_id is not None and body.repository_id != row.repository_id)
            or (body.repository_url is not None and body.repository_url != row.repository_url)
            or (body.auth_username is not None and body.auth_username != (row.auth_username or ""))
            or bool(new_token)
            or body.clear_credentials
        )

        if body.name is not None:
            row.name = body.name.strip()
        if row.provider == "CODEUP":
            if body.api_base_url is not None:
                if not body.api_base_url:
                    raise bad_request("Codeup OpenAPI 地址不能为空")
                row.api_base_url = body.api_base_url.rstrip("/")
            if body.organization_id is not None:
                if not body.organization_id:
                    raise bad_request("云效企业组织 ID 不能为空")
                row.organization_id = body.organization_id.strip()
            if body.repository_id is not None:
                if not body.repository_id:
                    raise bad_request("Codeup 仓库标识不能为空")
                row.repository_id = body.repository_id.strip()
        if body.repository_url is not None:
            row.repository_url = body.repository_url.strip()
        if row.provider == "GIT_HTTP":
            if body.clear_credentials:
                row.auth_username = ""
                row.access_token_encrypted = None
            elif body.auth_username is not None:
                row.auth_username = body.auth_username.strip()
        if body.default_branch is not None:
            row.default_branch = body.default_branch.strip()
        if new_token and not (row.provider == "GIT_HTTP" and body.clear_credentials):
            row.access_token_encrypted = encrypt_secret(new_token)
        if body.enabled is not None:
            row.enabled = body.enabled

        if connection_changed:
            # 连接参数或凭据变化后清空上次检测状态，避免显示过期的连通结论。
            row.connection_status = "unknown"
            row.last_error = None

        self._commit_unique(db, "同名代码仓库已存在")
        db.refresh(row)
        return self._to_response(row)

    def delete_repository(self, db: Session, repo_id: int, actor: User) -> None:
        """将未被活跃自动化项目绑定的代码仓库移入回收站。"""
        from app.lifecycle.service import delete_resource

        row = (
            db.query(AutomationCodeRepository).execution_options(include_deleted=True)
            .filter(AutomationCodeRepository.id == repo_id).first()
        )
        if row is None:
            raise not_found("代码仓库不存在")
        require_writable_project(db, row.project_id, actor)
        delete_resource(db, "automation_code_repository", repo_id, actor=actor, project_id=row.project_id)

    def test_connection(self, db: Session, repo_id: int, actor: User) -> CodeRepositoryTestResponse:
        """测试 Codeup 只读访问，读取仓库默认分支并自动补全未配置的仓库地址与默认分支。"""
        row = self._repo_for_write(db, repo_id, actor)
        self._assert_outbound_allowed(db, row)
        raw_token = self._decrypt_token(row)
        now = datetime.now()
        try:
            with self._client_session(row, raw_token) as client:
                repo_info = client.get_repository()
                branch_page = client.list_branches(page=1, per_page=20, fetch_all=False)
        except CodeupError as exc:
            safe_error = _redact_codeup_error(str(exc), raw_token)
            row.connection_status = "error"
            row.last_checked_at = now
            row.last_error = safe_error
            db.commit()
            raise bad_request(safe_error) from exc

        # 优先采用远端接口返回的默认分支；若仓库详情未返回，再尝试从分支列表的 defaultBranch 识别。
        remote_default = repo_info.default_branch
        if not remote_default:
            for item in branch_page.items:
                if item.default_branch:
                    remote_default = item.name
                    break

        if repo_info.repository_url and not row.repository_url:
            row.repository_url = repo_info.repository_url
        row.remote_default_branch = remote_default
        # 新绑定或尚未选定默认分支时优先采用远端默认分支；无法确定则保留空值由用户选择。
        if not row.default_branch and remote_default:
            row.default_branch = remote_default
        row.connection_status = "connected"
        row.last_checked_at = now
        row.last_error = None
        db.commit()

        needs_selection = not bool(row.default_branch)
        provider_label = "Git 仓库" if row.provider == "GIT_HTTP" else "Codeup"
        if needs_selection:
            msg = f"{provider_label}访问正常，但未能从远端识别默认分支，请从分支列表中选择默认分支"
        else:
            msg = f"{provider_label}访问正常，默认分支为 {row.default_branch}"
        return CodeRepositoryTestResponse(
            ok=True,
            message=msg,
            repository_url=row.repository_url,
            remote_default_branch=remote_default,
            resolved_default_branch=row.default_branch,
            needs_default_branch_selection=needs_selection,
            branch_sample_count=len(branch_page.items),
        )

    def list_branches(
        self,
        db: Session,
        repo_id: int,
        actor: User,
        *,
        page: int = 1,
        per_page: int = 50,
        search: str | None = None,
        fetch_all: bool = False,
    ) -> CodeBranchListResponse:
        """从云效 Codeup 实时查询真实分支列表（支持搜索和分页）。"""
        row = self._repo_for_read(db, repo_id, actor)
        if not row.enabled:
            raise bad_request("该代码仓库已停用")
        self._assert_outbound_allowed(db, row)
        raw_token = self._decrypt_token(row)
        try:
            with self._client_session(row, raw_token) as client:
                branch_page = client.list_branches(
                    page=page,
                    per_page=per_page,
                    search=search,
                    fetch_all=fetch_all,
                )
        except CodeupError as exc:
            raise bad_request(_redact_codeup_error(str(exc), raw_token)) from exc

        resolved_default = row.default_branch or row.remote_default_branch or ""
        if not resolved_default:
            for item in branch_page.items:
                if item.default_branch:
                    resolved_default = item.name
                    break

        return CodeBranchListResponse(
            items=[
                CodeBranchItem(
                    name=item.name,
                    commit_sha=item.commit_sha,
                    commit_short_sha=item.commit_short_sha,
                    commit_title=item.commit_title,
                    committed_at=item.committed_at,
                    default_branch=item.default_branch or (bool(resolved_default) and item.name == resolved_default),
                    protected=item.protected,
                )
                for item in branch_page.items
            ],
            page=branch_page.page,
            per_page=branch_page.per_page,
            next_page=branch_page.next_page,
            total=branch_page.total,
            total_pages=branch_page.total_pages,
            default_branch=resolved_default,
        )

    def resolve_branch_commit(
        self, db: Session, repo: AutomationCodeRepository, branch_name: str,
    ) -> CodeupBranchInfo:
        """触发构建前校验所选分支在 Codeup 中仍然存在，并解析最新提交 SHA。"""
        if not repo.enabled:
            raise bad_request("绑定的代码仓库已停用，无法校验分支")
        self._assert_outbound_allowed(db, repo)
        raw_token = self._decrypt_token(repo)
        try:
            with self._client_session(repo, raw_token) as client:
                return client.get_branch(branch_name)
        except CodeupError as exc:
            raise bad_request(_redact_codeup_error(str(exc), raw_token)) from exc

    def owned_repository(
        self, db: Session, project_id: int, repo_id: int,
    ) -> AutomationCodeRepository:
        """校验代码仓库归属当前项目，跨项目猜测 ID 一律按不存在返回 404。"""
        repo = db.get(AutomationCodeRepository, repo_id)
        if repo is None or repo.project_id != project_id:
            raise not_found("代码仓库不存在")
        return repo

    def _repo_for_read(self, db: Session, repo_id: int, actor: User) -> AutomationCodeRepository:
        """读权限校验（viewer+），越权与不存在统一返回 404。"""
        row = db.get(AutomationCodeRepository, repo_id)
        if row is None:
            raise not_found("代码仓库不存在")
        get_project_or_404(db, row.project_id, actor)
        return row

    def _repo_for_write(self, db: Session, repo_id: int, actor: User) -> AutomationCodeRepository:
        """写权限校验（member+），越权与不存在统一返回 404。"""
        row = db.get(AutomationCodeRepository, repo_id)
        if row is None:
            raise not_found("代码仓库不存在")
        require_writable_project(db, row.project_id, actor)
        return row

    def _assert_outbound_allowed(self, db: Session, row: AutomationCodeRepository) -> None:
        """校验代码仓库目标地址非空且端口合法（项目出站白名单已移除）。"""
        _ = db
        if row.provider == "GIT_HTTP":
            endpoint = (row.repository_url or "").strip()
            label = "Git 仓库地址"
        else:
            endpoint = (row.api_base_url or "").strip()
            label = "Codeup OpenAPI 地址"
        if not endpoint:
            raise bad_request(f"{label}未配置")
        try:
            _ = urlsplit(endpoint).port
        except ValueError as exc:
            raise bad_request(f"{label}端口不合法") from exc

    def _decrypt_token(self, row: AutomationCodeRepository) -> str:
        """解密访问令牌或 Git HTTP 密码；公开 Git 仓库允许无凭据。"""
        if row.provider == "GIT_HTTP" and not row.access_token_encrypted:
            if row.auth_username:
                raise bad_request("Git 密码未配置或无法解密，请重新编辑保存凭据")
            return ""
        token = decrypt_secret(row.access_token_encrypted)
        if not token:
            if row.provider == "GIT_HTTP":
                raise bad_request("Git 密码未配置或无法解密，请重新编辑保存凭据")
            raise bad_request("Codeup 访问令牌未配置或无法解密，请重新编辑保存令牌")
        return token

    @contextmanager
    def _client_session(
        self, row: AutomationCodeRepository, raw_token: str,
    ) -> Iterator[CodeupClient | GitHttpClient]:
        """按代码仓库接入类型构造客户端并管理生命周期。"""
        if row.provider == "GIT_HTTP":
            client: CodeupClient | GitHttpClient = GitHttpClient(
                repository_url=row.repository_url,
                username=row.auth_username or "",
                password=raw_token,
            )
        else:
            client = CodeupClient(
                api_base_url=row.api_base_url,
                organization_id=row.organization_id,
                repository_id=row.repository_id,
                access_token=raw_token,
            )
        try:
            yield client
        finally:
            client.close()

    @staticmethod
    def _to_response(row: AutomationCodeRepository) -> CodeRepositoryResponse:
        """组装不含明文凭据的代码仓库响应。"""
        return CodeRepositoryResponse(
            id=row.id,
            project_id=row.project_id,
            name=row.name,
            provider=row.provider or "CODEUP",
            api_base_url=row.api_base_url,
            organization_id=row.organization_id,
            repository_id=row.repository_id,
            repository_url=row.repository_url,
            auth_username=row.auth_username or "",
            default_branch=row.default_branch,
            remote_default_branch=row.remote_default_branch,
            token_configured=bool(row.access_token_encrypted),
            connection_status=row.connection_status or "unknown",
            last_checked_at=row.last_checked_at,
            last_error=row.last_error,
            enabled=row.enabled,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    @staticmethod
    def _commit_unique(db: Session, message: str) -> None:
        """把唯一约束冲突转换为 409。"""
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise conflict(message) from exc
