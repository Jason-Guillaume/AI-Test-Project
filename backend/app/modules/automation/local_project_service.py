"""授权本地项目工作区与可选远端 Git 仓库管理服务。"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.outbound_http import BlockedDestinationError, GuardedTransport
from app.modules.automation.models import GitRepository, LocalProject
from app.modules.automation.schemas import LocalProjectCreate, LocalProjectOut, LocalProjectUpdate
from app.modules.automation.workspace import (
    checkout_git_branch,
    detect_project_profile,
    get_git_workspace_status,
    validate_authorized_path,
)
from app.modules.projects.models import AuthorizedTarget
from app.modules.system.service import record_audit


def parse_git_smart_http_refs(pkt_text: str) -> list[str]:
    """解析可选远端 Git Smart HTTP `info/refs?service=git-upload-pack` 响应中的分支列表。"""
    branches: list[str] = []
    for match in re.finditer(r"refs/heads/([^\s\x00]+)", pkt_text):
        name = match.group(1).strip()
        if name and name not in branches:
            branches.append(name)
    return branches


def parse_jenkins_mcp_payload(raw_text: str) -> dict[str, Any]:
    """[已废弃兼容别名] 仅供未迁移的 agents/service.py 解析通用 MCP SSE JSON 帧。"""
    text = raw_text.strip()
    data_obj: Any = None
    if "data:" in text:
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("data:"):
                candidate = line[5:].strip()
                if candidate and candidate != "[DONE]":
                    try:
                        data_obj = json.loads(candidate)
                        break
                    except json.JSONDecodeError:
                        continue
    if data_obj is None:
        data_obj = json.loads(text)
    if isinstance(data_obj, list):
        first = data_obj[0] if data_obj else {}
        if isinstance(first, dict) and "text" in first:
            try:
                inner = json.loads(str(first["text"]))
                data_obj = inner[0] if isinstance(inner, list) and inner else inner
            except json.JSONDecodeError:
                data_obj = {"raw_text": str(first["text"])}
        elif isinstance(first, dict):
            data_obj = first
        else:
            data_obj = {"items": data_obj}
    if not isinstance(data_obj, dict):
        data_obj = {"value": data_obj}
    return {"payload": data_obj}


def _to_local_project_out(lp: LocalProject) -> LocalProjectOut:
    secret_keys: list[str] = []
    if lp.secret_env_encrypted:
        try:
            data = json.loads(decrypt_secret(lp.secret_env_encrypted))
            if isinstance(data, dict):
                secret_keys = sorted(str(k) for k in data)
        except Exception:  # noqa: BLE001
            pass
    return LocalProjectOut(
        id=lp.id,
        project_id=lp.project_id,
        name=lp.name,
        root_path=lp.root_path,
        default_branch=lp.default_branch,
        remote_git_url=lp.remote_git_url,
        detected_profile=lp.detected_profile or {},
        env_vars=lp.env_vars or {},
        secret_env_keys=secret_keys,
        runtime_config=lp.runtime_config or {},
        artifact_globs=lp.artifact_globs or [],
        description=lp.description,
        created_at=lp.created_at,
        updated_at=lp.updated_at,
    )


class LocalProjectService:
    """授权本地项目管理与可选远端 Git 代码来源服务。"""

    @staticmethod
    def list_local_projects(db: Session, auth: AuthContext, project_id: int) -> list[LocalProjectOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(LocalProject).where(LocalProject.project_id == project_id).order_by(LocalProject.id.desc())
        ).all()
        return [_to_local_project_out(r) for r in rows]

    @staticmethod
    def create_local_project(
        db: Session, auth: AuthContext, project_id: int, body: LocalProjectCreate
    ) -> LocalProjectOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        resolved = validate_authorized_path(body.root_path, must_exist=True)
        profile = detect_project_profile(resolved)
        secret_enc = encrypt_secret(json.dumps(body.secret_env_vars, ensure_ascii=False)) if body.secret_env_vars else ""

        lp = LocalProject(
            project_id=project_id,
            name=body.name,
            root_path=str(resolved),
            default_branch=body.default_branch or (profile.get("git", {}).get("current_branch") or "main"),
            remote_git_url=body.remote_git_url,
            detected_profile=profile,
            env_vars=body.env_vars,
            secret_env_encrypted=secret_enc,
            runtime_config=body.runtime_config,
            artifact_globs=body.artifact_globs,
            description=body.description,
        )
        db.add(lp)
        db.flush()
        record_audit(
            db,
            action="local_project.register",
            resource_type="local_project",
            resource_id=lp.id,
            summary=f"注册授权本地项目：{lp.name} ({lp.root_path})",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(lp)
        return _to_local_project_out(lp)

    @staticmethod
    def update_local_project(
        db: Session, auth: AuthContext, project_id: int, local_project_id: int, body: LocalProjectUpdate
    ) -> LocalProjectOut:
        require_project_role(db, auth, project_id, min_role="owner")
        lp = db.scalar(
            select(LocalProject).where(LocalProject.id == local_project_id, LocalProject.project_id == project_id)
        )
        if lp is None:
            raise AppError(404, "LOCAL_PROJECT_NOT_FOUND", "本地项目不存在")

        data = body.model_dump(exclude_unset=True)
        secret_vars = data.pop("secret_env_vars", None)
        for k, v in data.items():
            setattr(lp, k, v)
        if secret_vars is not None:
            lp.secret_env_encrypted = encrypt_secret(json.dumps(secret_vars, ensure_ascii=False)) if secret_vars else ""
        db.commit()
        db.refresh(lp)
        return _to_local_project_out(lp)

    @staticmethod
    def inspect_local_project(
        db: Session, auth: AuthContext, project_id: int, local_project_id: int
    ) -> LocalProjectOut:
        """重新扫描本地目录语言、依赖、构建配置与 Git 分支状态。"""
        require_project_role(db, auth, project_id, min_role="tester")
        lp = db.scalar(
            select(LocalProject).where(LocalProject.id == local_project_id, LocalProject.project_id == project_id)
        )
        if lp is None:
            raise AppError(404, "LOCAL_PROJECT_NOT_FOUND", "本地项目不存在")
        resolved = validate_authorized_path(lp.root_path, must_exist=True)
        lp.detected_profile = detect_project_profile(resolved)
        db.commit()
        db.refresh(lp)
        return _to_local_project_out(lp)

    @staticmethod
    def checkout_local_project_branch(
        db: Session, auth: AuthContext, project_id: int, local_project_id: int, branch: str
    ) -> dict[str, Any]:
        require_project_role(db, auth, project_id, min_role="tester")
        lp = db.scalar(
            select(LocalProject).where(LocalProject.id == local_project_id, LocalProject.project_id == project_id)
        )
        if lp is None:
            raise AppError(404, "LOCAL_PROJECT_NOT_FOUND", "本地项目不存在")
        resolved = validate_authorized_path(lp.root_path, must_exist=True)
        git_state = checkout_git_branch(resolved, branch)
        lp.default_branch = git_state.get("current_branch") or branch
        lp.detected_profile = {**(lp.detected_profile or {}), "git": git_state}
        db.commit()
        return git_state

    @staticmethod
    def get_local_project_git_status(
        db: Session, auth: AuthContext, project_id: int, local_project_id: int
    ) -> dict[str, Any]:
        require_project_role(db, auth, project_id, min_role="viewer")
        lp = db.scalar(
            select(LocalProject).where(LocalProject.id == local_project_id, LocalProject.project_id == project_id)
        )
        if lp is None:
            raise AppError(404, "LOCAL_PROJECT_NOT_FOUND", "本地项目不存在")
        resolved = validate_authorized_path(lp.root_path, must_exist=True)
        return get_git_workspace_status(resolved)

    @staticmethod
    def list_repositories(db: Session, auth: AuthContext, project_id: int) -> list[GitRepository]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(
            db.scalars(
                select(GitRepository).where(GitRepository.project_id == project_id).order_by(GitRepository.id.desc())
            ).all()
        )

    @staticmethod
    def create_repository(db: Session, auth: AuthContext, project_id: int, data: dict[str, Any]) -> GitRepository:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        repo = GitRepository(project_id=project_id, **data)
        db.add(repo)
        db.flush()
        record_audit(
            db,
            action="git_repo.create",
            resource_type="git_repository",
            resource_id=repo.id,
            summary=f"接入可选远端 Git 仓库：{repo.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(repo)
        return repo

    @staticmethod
    def sync_repository_branches(db: Session, auth: AuthContext, project_id: int, repo_id: int) -> list[str]:
        """通过受控出站 HTTP 查询远端 Git 分支（防 SSRF、禁止重定向，仅放行授权目标或公网地址）。"""
        require_project_role(db, auth, project_id, min_role="tester")
        repo = db.scalar(select(GitRepository).where(GitRepository.id == repo_id, GitRepository.project_id == project_id))
        if repo is None:
            raise AppError(404, "REPO_NOT_FOUND", "Git 仓库不存在")

        parsed = urlparse(repo.repo_url.strip())
        scheme = (parsed.scheme or "").lower()
        host = (parsed.hostname or "").lower()
        if scheme not in {"http", "https"} or not host:
            raise AppError(400, "INVALID_REPO_URL", "远端 Git 仓库地址必须为合法的 http/https URL")
        port = parsed.port or (443 if scheme == "https" else 80)

        authorized = (
            db.scalar(
                select(AuthorizedTarget.id).where(
                    AuthorizedTarget.project_id == project_id,
                    AuthorizedTarget.scheme == scheme,
                    AuthorizedTarget.host == host,
                    AuthorizedTarget.port == port,
                )
            )
            is not None
        )
        url = f"{repo.repo_url.rstrip('/')}/info/refs?service=git-upload-pack"
        client_kwargs: dict[str, Any] = {
            "timeout": 10.0,
            "follow_redirects": False,
            "trust_env": False,
        }
        if not authorized:
            client_kwargs["transport"] = GuardedTransport()

        try:
            with httpx.Client(**client_kwargs) as client:
                resp = client.get(url)
                if resp.status_code in {301, 302, 303, 307, 308}:
                    raise AppError(502, "GIT_HTTP_REDIRECT_BLOCKED", "禁止自动跟随 Git 仓库 HTTP 重定向以防 SSRF 绕过")
                if resp.status_code >= 400:
                    raise AppError(502, "GIT_HTTP_ERROR", f"Git Smart HTTP 返回 {resp.status_code}")
                branches = parse_git_smart_http_refs(resp.text)
        except AppError:
            raise
        except BlockedDestinationError as exc:
            raise AppError(403, "SSRF_BLOCKED", str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise AppError(502, "GIT_HTTP_ERROR", f"查询 Git 分支失败：{exc}") from exc
        repo.cached_branches = branches or [repo.default_branch]
        db.commit()
        return repo.cached_branches
