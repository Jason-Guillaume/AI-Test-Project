"""平台原生本地项目管理与自动化流水线业务服务。

彻底移除 Jenkins / Dagu / 云效等外部 CI Provider、外部构建编号及外部 CI 连接逻辑。
所有构建与测试任务通过统一 ExecutionService / ExecutionEngine 在授权本地工作区异步执行。
"""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.automation import executor as _pipeline_executor  # noqa: F401  # 确保向统一执行引擎注册 pipeline handler
from app.modules.automation.dag import (
    compute_rerun_step_keys,
    parse_pipeline_definition,
    validate_pipeline_dag,
)
from app.modules.automation.models import (
    GitRepository,
    LocalProject,
    Pipeline,
    PipelineRun,
    PipelineStepRun,
    PipelineVersion,
)
from app.modules.automation.reporters import read_log_page
from app.modules.automation.scheduler import pipeline_scheduler, validate_cron_expression
from app.modules.automation.schemas import (
    LocalProjectCreate,
    LocalProjectOut,
    LocalProjectUpdate,
    PipelineCreate,
    PipelineOut,
    PipelinePublishRequest,
    PipelineRerunRequest,
    PipelineRunOut,
    PipelineStepRunOut,
    PipelineTriggerRequest,
    PipelineUpdate,
    PipelineValidateResponse,
    PipelineVersionOut,
)
from app.modules.automation.workspace import (
    checkout_git_branch,
    detect_project_profile,
    get_git_workspace_status,
    validate_authorized_path,
)
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import Job
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.system.service import record_audit


def parse_git_smart_http_refs(pkt_text: str) -> list[str]:
    """解析可选远端 Git Smart HTTP `info/refs?service=git-upload-pack` 响应中的分支列表。"""
    branches: list[str] = []
    for m in re.finditer(r"refs/heads/([^\s\x00]+)", pkt_text):
        name = m.group(1).strip()
        if name and name not in branches:
            branches.append(name)
    return branches


def parse_jenkins_mcp_payload(raw_text: str) -> dict[str, Any]:
    """[已废弃兼容别名] 仅供未迁移的 agents/service.py 解析通用 MCP SSE JSON 帧。

    已彻底移除 Jenkins 构建编号提取与外部 CI 语义；待 agents 模块迁出后将完全删除。
    """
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
                secret_keys = sorted(str(k) for k in data.keys())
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


def _to_pipeline_run_out(db: Session, run: PipelineRun) -> PipelineRunOut:
    step_rows = db.scalars(
        select(PipelineStepRun)
        .where(PipelineStepRun.pipeline_run_id == run.id)
        .order_by(PipelineStepRun.id.asc())
    ).all()
    out = PipelineRunOut.model_validate(run)
    out.steps = [PipelineStepRunOut.model_validate(s) for s in step_rows]
    return out


class AutomationService:
    """原生本地项目管理、DAG 流水线全生命周期与执行门面服务。"""

    # ─── 授权本地项目管理 ────────────────────────────────────────────────────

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

    # ─── 可选远端 Git 代码来源（不属于外部 CI） ──────────────────────────────

    @staticmethod
    def list_repositories(db: Session, auth: AuthContext, project_id: int) -> list[GitRepository]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(
            db.scalars(select(GitRepository).where(GitRepository.project_id == project_id).order_by(GitRepository.id.desc())).all()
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
        require_project_role(db, auth, project_id, min_role="tester")
        repo = db.scalar(select(GitRepository).where(GitRepository.id == repo_id, GitRepository.project_id == project_id))
        if repo is None:
            raise AppError(404, "REPO_NOT_FOUND", "Git 仓库不存在")
        url = f"{repo.repo_url.rstrip('/')}/info/refs?service=git-upload-pack"
        try:
            with httpx.Client(timeout=10.0, follow_redirects=True, trust_env=False) as client:
                resp = client.get(url)
                if resp.status_code >= 400:
                    raise AppError(502, "GIT_HTTP_ERROR", f"Git Smart HTTP 返回 {resp.status_code}")
                branches = parse_git_smart_http_refs(resp.text)
        except AppError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AppError(502, "GIT_HTTP_ERROR", f"查询 Git 分支失败：{exc}") from exc
        repo.cached_branches = branches or [repo.default_branch]
        db.commit()
        return repo.cached_branches

    # ─── 流水线草稿、校验、版本与发布 ────────────────────────────────────────

    @staticmethod
    def list_pipelines(db: Session, auth: AuthContext, project_id: int) -> list[PipelineOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(select(Pipeline).where(Pipeline.project_id == project_id).order_by(Pipeline.id.desc())).all()
        return [PipelineOut.model_validate(p) for p in rows]

    @staticmethod
    def get_pipeline(db: Session, auth: AuthContext, project_id: int, pipeline_id: int) -> PipelineOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        pipe = db.scalar(select(Pipeline).where(Pipeline.id == pipeline_id, Pipeline.project_id == project_id))
        if pipe is None:
            raise AppError(404, "PIPELINE_NOT_FOUND", "流水线不存在")
        return PipelineOut.model_validate(pipe)

    @staticmethod
    def validate_pipeline_definition(
        definition_format: str, definition_yaml: str, definition_json: dict[str, Any]
    ) -> PipelineValidateResponse:
        try:
            steps = parse_pipeline_definition(
                definition_format=definition_format,
                definition_yaml=definition_yaml,
                definition_json=definition_json,
            )
            dag = validate_pipeline_dag(steps)
            return PipelineValidateResponse(
                valid=True,
                warnings=dag.warnings,
                layers=dag.layers,
                step_count=len(dag.steps),
                requires_approval=dag.requires_approval,
            )
        except AppError as exc:
            return PipelineValidateResponse(valid=False, errors=[exc.message])

    @staticmethod
    def create_pipeline(
        db: Session, auth: AuthContext, project_id: int, body: PipelineCreate | dict[str, Any]
    ) -> Pipeline:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        req = body if isinstance(body, PipelineCreate) else PipelineCreate.model_validate(body)

        if req.local_project_id is not None:
            lp = db.scalar(
                select(LocalProject).where(LocalProject.id == req.local_project_id, LocalProject.project_id == project_id)
            )
            if lp is None:
                raise AppError(404, "LOCAL_PROJECT_NOT_FOUND", "绑定的本地项目不存在")

        if req.schedule_cron.strip():
            validate_cron_expression(req.schedule_cron)

        # 若提交了步骤定义则立即校验 DAG 与高危命令
        requires_approval = req.require_approval
        if req.definition_yaml.strip() or req.definition_json:
            steps = parse_pipeline_definition(
                definition_format=req.definition_format,
                definition_yaml=req.definition_yaml,
                definition_json=req.definition_json,
            )
            dag = validate_pipeline_dag(steps)
            if dag.requires_approval:
                requires_approval = True

        pipe = Pipeline(
            project_id=project_id,
            local_project_id=req.local_project_id,
            repository_id=req.repository_id,
            name=req.name,
            status="draft",
            current_version=1,
            definition_format=req.definition_format,
            definition_yaml=req.definition_yaml,
            definition_json=req.definition_json,
            default_params=req.default_params,
            fail_fast=req.fail_fast,
            timeout_seconds=req.timeout_seconds,
            max_retries=req.max_retries,
            is_idempotent=req.is_idempotent,
            require_approval=requires_approval,
            schedule_cron=req.schedule_cron.strip(),
            schedule_enabled=req.schedule_enabled,
            notify_webhook_url=req.notify_webhook_url,
            description=req.description,
            created_by=auth.user_id,
        )
        db.add(pipe)
        db.flush()

        db.add(
            PipelineVersion(
                pipeline_id=pipe.id,
                version_number=1,
                status="draft",
                definition_format=pipe.definition_format,
                definition_yaml=pipe.definition_yaml,
                definition_json=pipe.definition_json,
                change_note="初始草稿",
                created_by=auth.user_id,
            )
        )
        record_audit(
            db,
            action="pipeline.create",
            resource_type="pipeline",
            resource_id=pipe.id,
            summary=f"创建本地自动化流水线：{pipe.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(pipe)
        return pipe

    @staticmethod
    def update_pipeline(
        db: Session, auth: AuthContext, project_id: int, pipeline_id: int, body: PipelineUpdate
    ) -> PipelineOut:
        require_project_role(db, auth, project_id, min_role="tester")
        pipe = db.scalar(select(Pipeline).where(Pipeline.id == pipeline_id, Pipeline.project_id == project_id))
        if pipe is None:
            raise AppError(404, "PIPELINE_NOT_FOUND", "流水线不存在")

        updates = body.model_dump(exclude_unset=True)
        change_note = str(updates.pop("change_note", "") or "更新草稿")
        if "schedule_cron" in updates and str(updates["schedule_cron"] or "").strip():
            validate_cron_expression(str(updates["schedule_cron"]))

        definition_changed = any(k in updates for k in ("definition_format", "definition_yaml", "definition_json"))
        for k, v in updates.items():
            setattr(pipe, k, v)

        if definition_changed and (pipe.definition_yaml.strip() or pipe.definition_json):
            steps = parse_pipeline_definition(
                definition_format=pipe.definition_format,
                definition_yaml=pipe.definition_yaml,
                definition_json=pipe.definition_json,
            )
            dag = validate_pipeline_dag(steps)
            if dag.requires_approval:
                pipe.require_approval = True
            pipe.current_version += 1
            db.add(
                PipelineVersion(
                    pipeline_id=pipe.id,
                    version_number=pipe.current_version,
                    status="draft",
                    definition_format=pipe.definition_format,
                    definition_yaml=pipe.definition_yaml,
                    definition_json=pipe.definition_json,
                    change_note=change_note,
                    created_by=auth.user_id,
                )
            )

        db.commit()
        db.refresh(pipe)
        AutomationService._sync_schedule(pipe)
        return PipelineOut.model_validate(pipe)

    @staticmethod
    def publish_pipeline(
        db: Session, auth: AuthContext, project_id: int, pipeline_id: int, body: PipelinePublishRequest
    ) -> PipelineOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        pipe = db.scalar(select(Pipeline).where(Pipeline.id == pipeline_id, Pipeline.project_id == project_id))
        if pipe is None:
            raise AppError(404, "PIPELINE_NOT_FOUND", "流水线不存在")

        steps = parse_pipeline_definition(
            definition_format=pipe.definition_format,
            definition_yaml=pipe.definition_yaml,
            definition_json=pipe.definition_json,
        )
        dag = validate_pipeline_dag(steps)
        if dag.requires_approval:
            pipe.require_approval = True

        now = datetime.now(UTC)
        ver = db.scalar(
            select(PipelineVersion).where(
                PipelineVersion.pipeline_id == pipe.id,
                PipelineVersion.version_number == pipe.current_version,
            )
        )
        if ver is None:
            ver = PipelineVersion(
                pipeline_id=pipe.id,
                version_number=pipe.current_version,
                status="published",
                definition_format=pipe.definition_format,
                definition_yaml=pipe.definition_yaml,
                definition_json=pipe.definition_json,
                change_note=body.change_note or f"发布版本 v{pipe.current_version}",
                created_by=auth.user_id,
                published_at=now,
            )
            db.add(ver)
        else:
            ver.status = "published"
            ver.published_at = now
            if body.change_note:
                ver.change_note = body.change_note

        pipe.status = "published"
        pipe.published_version = pipe.current_version
        record_audit(
            db,
            action="pipeline.publish",
            resource_type="pipeline",
            resource_id=pipe.id,
            summary=f"发布流水线 {pipe.name} v{pipe.published_version}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(pipe)
        AutomationService._sync_schedule(pipe)
        return PipelineOut.model_validate(pipe)

    @staticmethod
    def list_pipeline_versions(
        db: Session, auth: AuthContext, project_id: int, pipeline_id: int
    ) -> list[PipelineVersionOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        pipe = db.scalar(select(Pipeline).where(Pipeline.id == pipeline_id, Pipeline.project_id == project_id))
        if pipe is None:
            raise AppError(404, "PIPELINE_NOT_FOUND", "流水线不存在")
        rows = db.scalars(
            select(PipelineVersion)
            .where(PipelineVersion.pipeline_id == pipeline_id)
            .order_by(PipelineVersion.version_number.desc())
        ).all()
        return [PipelineVersionOut.model_validate(v) for v in rows]

    # ─── 触发执行、从失败步骤重跑、历史与日志 ────────────────────────────────

    @staticmethod
    def trigger_pipeline_run(
        db: Session,
        auth: AuthContext,
        project_id: int,
        pipeline_id: int,
        req: PipelineTriggerRequest,
    ) -> PipelineRunOut:
        """提交本地流水线到统一执行引擎异步执行（绝不阻塞 FastAPI 请求线程）。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        pipe = db.scalar(select(Pipeline).where(Pipeline.id == pipeline_id, Pipeline.project_id == project_id))
        if pipe is None:
            raise AppError(404, "PIPELINE_NOT_FOUND", "流水线不存在")
        if pipe.local_project_id is None:
            raise AppError(400, "LOCAL_PROJECT_REQUIRED", "请先为流水线绑定授权本地项目工作区")

        version_num = pipe.current_version if req.use_draft or not pipe.published_version else pipe.published_version
        ver = db.scalar(
            select(PipelineVersion).where(
                PipelineVersion.pipeline_id == pipe.id,
                PipelineVersion.version_number == version_num,
            )
        )
        def_format = ver.definition_format if ver else pipe.definition_format
        def_yaml = ver.definition_yaml if ver else pipe.definition_yaml
        def_json = ver.definition_json if ver else pipe.definition_json

        steps = parse_pipeline_definition(
            definition_format=def_format,
            definition_yaml=def_yaml,
            definition_json=def_json,
        )
        dag = validate_pipeline_dag(steps)
        need_approval = bool(pipe.require_approval or dag.requires_approval)

        merged_params = {**(pipe.default_params or {}), **(req.params or {})}
        job, deduplicated = execution_engine.submit_job(
            db,
            org_id=org_id,
            project_id=project_id,
            job_type="pipeline",
            user_id=auth.user_id,
            payload={},  # 创建 PipelineRun 后回填
            priority=req.priority,
            depends_on_job_ids=req.depends_on_job_ids,
            idempotency_key=req.idempotency_key,
            is_idempotent=pipe.is_idempotent,
            max_retries=pipe.max_retries,
            timeout_seconds=pipe.timeout_seconds,
            require_approval=need_approval,
            auto_dispatch=False,
        )

        if deduplicated:
            existing_run = db.scalar(select(PipelineRun).where(PipelineRun.job_id == job.id))
            if existing_run is not None:
                return _to_pipeline_run_out(db, existing_run)

        test_run = ExecutionService.create_run(
            db,
            org_id=org_id,
            project_id=project_id,
            run_type="pipeline",
            name=f"{pipe.name} v{version_num} ({req.branch})",
            user_id=auth.user_id,
            job_id=job.id,
        )
        p_run = PipelineRun(
            project_id=project_id,
            pipeline_id=pipe.id,
            local_project_id=pipe.local_project_id,
            job_id=job.id,
            test_run_id=test_run.id,
            version_number=version_num,
            trigger_source=req.trigger_source,
            branch=req.branch,
            params_json=merged_params,
            status=job.status,
            triggered_by=auth.user_id,
        )
        db.add(p_run)
        db.flush()

        for step in steps:
            db.add(
                PipelineStepRun(
                    pipeline_run_id=p_run.id,
                    step_key=step.id,
                    name=step.name or step.id,
                    command=" ".join(step.command) if isinstance(step.command, list) else step.command,
                    depends_on=list(step.depends_on),
                    status="queued",
                )
            )

        job.payload = {
            "pipeline_id": pipe.id,
            "pipeline_run_id": p_run.id,
            "test_run_id": test_run.id,
            "definition_format": def_format,
            "definition_yaml": def_yaml,
            "definition_json": def_json,
        }
        record_audit(
            db,
            action="pipeline.trigger",
            resource_type="pipeline_run",
            resource_id=p_run.id,
            summary=f"触发本地流水线：{pipe.name}（Job #{job.id}，来源={req.trigger_source}）",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(p_run)

        if job.status == "queued":
            execution_engine.dispatch_pending_jobs()
        return _to_pipeline_run_out(db, p_run)

    @staticmethod
    def trigger_pipeline(
        db: Session,
        auth: AuthContext,
        project_id: int,
        pipeline_id: int,
        *,
        branch: str = "main",
        params: dict[str, Any] | None = None,
    ) -> TestRunOut:
        """兼容 Agent 工具与原有签名：转调原生本地流水线异步执行引擎，返回关联 TestRunOut。"""
        p_run = AutomationService.trigger_pipeline_run(
            db,
            auth,
            project_id,
            pipeline_id,
            PipelineTriggerRequest(branch=branch, params=params or {}, trigger_source="agent"),
        )
        return ExecutionService.get_run(db, auth, project_id, p_run.test_run_id)

    @staticmethod
    def rerun_from_failed(
        db: Session,
        auth: AuthContext,
        project_id: int,
        pipeline_run_id: int,
        req: PipelineRerunRequest,
    ) -> PipelineRunOut:
        """从失败步骤重新执行：跳过前次已成功步骤，仅重跑失败步骤及其下游依赖。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        prev_run = db.scalar(
            select(PipelineRun).where(PipelineRun.id == pipeline_run_id, PipelineRun.project_id == project_id)
        )
        if prev_run is None:
            raise AppError(404, "PIPELINE_RUN_NOT_FOUND", "历史执行记录不存在")

        pipe = db.get(Pipeline, prev_run.pipeline_id)
        if pipe is None:
            raise AppError(404, "PIPELINE_NOT_FOUND", "流水线不存在")

        ver = db.scalar(
            select(PipelineVersion).where(
                PipelineVersion.pipeline_id == pipe.id,
                PipelineVersion.version_number == prev_run.version_number,
            )
        )
        def_format = ver.definition_format if ver else pipe.definition_format
        def_yaml = ver.definition_yaml if ver else pipe.definition_yaml
        def_json = ver.definition_json if ver else pipe.definition_json
        steps = parse_pipeline_definition(
            definition_format=def_format,
            definition_yaml=def_yaml,
            definition_json=def_json,
        )
        dag = validate_pipeline_dag(steps)

        prev_steps = db.scalars(
            select(PipelineStepRun).where(PipelineStepRun.pipeline_run_id == prev_run.id)
        ).all()
        prev_status_map = {s.step_key: s.status for s in prev_steps}
        carried_outputs = {s.step_key: dict(s.output_vars or {}) for s in prev_steps if s.status == "succeeded"}
        rerun_keys = compute_rerun_step_keys(dag, prev_status_map)
        if not rerun_keys:
            raise AppError(400, "NO_FAILED_STEPS", "前次执行所有步骤均已成功，无需从失败步骤重跑")

        merged_params = {**(prev_run.params_json or {}), **(req.params or {})}
        job, _ = execution_engine.submit_job(
            db,
            org_id=org_id,
            project_id=project_id,
            job_type="pipeline",
            user_id=auth.user_id,
            payload={},
            priority=req.priority,
            is_idempotent=pipe.is_idempotent,
            max_retries=pipe.max_retries,
            timeout_seconds=pipe.timeout_seconds,
            require_approval=bool(pipe.require_approval or dag.requires_approval),
            auto_dispatch=False,
        )
        test_run = ExecutionService.create_run(
            db,
            org_id=org_id,
            project_id=project_id,
            run_type="pipeline",
            name=f"{pipe.name} v{prev_run.version_number} 重跑 (#{prev_run.id})",
            user_id=auth.user_id,
            job_id=job.id,
        )
        new_run = PipelineRun(
            project_id=project_id,
            pipeline_id=pipe.id,
            local_project_id=prev_run.local_project_id,
            job_id=job.id,
            test_run_id=test_run.id,
            version_number=prev_run.version_number,
            trigger_source="rerun",
            parent_run_id=prev_run.id,
            branch=prev_run.branch,
            params_json=merged_params,
            status=job.status,
            triggered_by=auth.user_id,
        )
        db.add(new_run)
        db.flush()

        for step in steps:
            reused = step.id not in rerun_keys
            db.add(
                PipelineStepRun(
                    pipeline_run_id=new_run.id,
                    step_key=step.id,
                    name=step.name or step.id,
                    command=" ".join(step.command) if isinstance(step.command, list) else step.command,
                    depends_on=list(step.depends_on),
                    status="succeeded" if reused else "queued",
                    output_vars=carried_outputs.get(step.id, {}) if reused else {},
                    error_message="复用前次成功结果" if reused else "",
                )
            )

        job.payload = {
            "pipeline_id": pipe.id,
            "pipeline_run_id": new_run.id,
            "test_run_id": test_run.id,
            "definition_format": def_format,
            "definition_yaml": def_yaml,
            "definition_json": def_json,
            "rerun_step_keys": sorted(rerun_keys),
            "carried_outputs": carried_outputs,
        }
        db.commit()
        db.refresh(new_run)

        if job.status == "queued":
            execution_engine.dispatch_pending_jobs()
        return _to_pipeline_run_out(db, new_run)

    @staticmethod
    def list_pipeline_runs(
        db: Session, auth: AuthContext, project_id: int, pipeline_id: int | None = None, *, limit: int = 50
    ) -> list[PipelineRunOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(PipelineRun).where(PipelineRun.project_id == project_id)
        if pipeline_id is not None:
            stmt = stmt.where(PipelineRun.pipeline_id == pipeline_id)
        rows = db.scalars(stmt.order_by(PipelineRun.id.desc()).limit(limit)).all()
        return [_to_pipeline_run_out(db, r) for r in rows]

    @staticmethod
    def get_pipeline_run(db: Session, auth: AuthContext, project_id: int, pipeline_run_id: int) -> PipelineRunOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        run = db.scalar(
            select(PipelineRun).where(PipelineRun.id == pipeline_run_id, PipelineRun.project_id == project_id)
        )
        if run is None:
            raise AppError(404, "PIPELINE_RUN_NOT_FOUND", "流水线执行记录不存在")
        # 同步最新 Job 状态（处理取消/审批态同步展示）
        job = db.get(Job, run.job_id)
        if job is not None and run.status != job.status and job.status in {"queued", "waiting_approval", "cancelled"}:
            run.status = job.status
            db.commit()
        return _to_pipeline_run_out(db, run)

    @staticmethod
    def get_step_log_page(
        db: Session,
        auth: AuthContext,
        project_id: int,
        pipeline_run_id: int,
        step_key: str,
        *,
        offset: int = 0,
        limit_bytes: int = 32768,
    ) -> dict[str, Any]:
        require_project_role(db, auth, project_id, min_role="viewer")
        run = db.scalar(
            select(PipelineRun).where(PipelineRun.id == pipeline_run_id, PipelineRun.project_id == project_id)
        )
        if run is None:
            raise AppError(404, "PIPELINE_RUN_NOT_FOUND", "流水线执行记录不存在")
        step = db.scalar(
            select(PipelineStepRun).where(
                PipelineStepRun.pipeline_run_id == pipeline_run_id,
                PipelineStepRun.step_key == step_key,
            )
        )
        if step is None:
            raise AppError(404, "STEP_NOT_FOUND", "流水线步骤不存在")
        if not step.log_storage_path:
            return {"offset": 0, "next_offset": 0, "total_bytes": 0, "has_more": False, "content": ""}
        return read_log_page(step.log_storage_path, offset=offset, limit_bytes=limit_bytes)

    @staticmethod
    def _sync_schedule(pipe: Pipeline) -> None:
        if pipe.status != "published" or not pipe.schedule_enabled or not pipe.schedule_cron:
            pipeline_scheduler.remove_pipeline_schedule(pipe.id)
            return

        def _scheduled_callback(pid: int) -> None:
            from app.core.database import SessionLocal

            with SessionLocal() as sdb:
                p = sdb.get(Pipeline, pid)
                if p is None or p.status != "published" or not p.schedule_enabled:
                    return
                sys_auth = AuthContext(user_id=p.created_by or 1, username="scheduler", is_admin=True)
                AutomationService.trigger_pipeline_run(
                    sdb,
                    sys_auth,
                    p.project_id,
                    p.id,
                    PipelineTriggerRequest(trigger_source="schedule"),
                )

        pipeline_scheduler.sync_pipeline_schedule(
            pipeline_id=pipe.id,
            cron_expr=pipe.schedule_cron,
            enabled=True,
            callback=_scheduled_callback,
        )
