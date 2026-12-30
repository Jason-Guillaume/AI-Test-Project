"""流水线定义、DAG 校验、草稿版本管理与发布服务。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.automation.dag import parse_pipeline_definition, validate_pipeline_dag
from app.modules.automation.models import GitRepository, LocalProject, Pipeline, PipelineVersion
from app.modules.automation.scheduler import resolve_timezone, validate_cron_expression
from app.modules.automation.schemas import (
    PipelineCreate,
    PipelineOut,
    PipelinePublishRequest,
    PipelineUpdate,
    PipelineValidateResponse,
    PipelineVersionOut,
)
from app.modules.notifications.models import NotificationChannel
from app.modules.projects.models import Environment
from app.modules.system.service import record_audit

_SCHEDULE_REVISION_FIELDS = {
    "schedule_cron",
    "schedule_enabled",
    "schedule_timezone",
    "schedule_branch",
    "schedule_environment_id",
    "schedule_overlap_policy",
    "schedule_misfire_grace_seconds",
}


def _to_pipeline_out(pipe: Pipeline) -> PipelineOut:
    out = PipelineOut.model_validate(pipe)
    if pipe.status == "published" and pipe.schedule_enabled and pipe.schedule_cron and pipe.schedule_cron.strip():
        try:
            out.next_scheduled_run_at = validate_cron_expression(
                pipe.schedule_cron, pipe.schedule_timezone or "UTC"
            )
        except AppError:
            out.next_scheduled_run_at = None
    return out


def _validate_pipeline_bindings(
    db: Session,
    project_id: int,
    *,
    require_source: bool = False,
    local_project_id: int | None = None,
    repository_id: int | None = None,
    environment_id: int | None = None,
    notify_channel_id: int | None = None,
) -> None:
    if require_source and local_project_id is None and repository_id is None:
        raise AppError(400, "PIPELINE_SOURCE_REQUIRED", "请先在编排与代码源中绑定本地项目或远端仓库")
    if local_project_id is not None:
        lp = db.scalar(select(LocalProject.id).where(LocalProject.id == local_project_id, LocalProject.project_id == project_id))
        if lp is None:
            raise AppError(404, "LOCAL_PROJECT_NOT_FOUND", "绑定的本地项目不存在")
    if repository_id is not None:
        repo = db.scalar(select(GitRepository.id).where(GitRepository.id == repository_id, GitRepository.project_id == project_id))
        if repo is None:
            raise AppError(404, "REPO_NOT_FOUND", "绑定的 Git 仓库不存在")
    if environment_id is not None:
        env = db.scalar(select(Environment.id).where(Environment.id == environment_id, Environment.project_id == project_id))
        if env is None:
            raise AppError(404, "ENVIRONMENT_NOT_FOUND", "绑定的测试环境不存在")
    if notify_channel_id is not None:
        ch = db.scalar(
            select(NotificationChannel.id).where(
                NotificationChannel.id == notify_channel_id,
                NotificationChannel.project_id == project_id,
            )
        )
        if ch is None:
            raise AppError(404, "CHANNEL_NOT_FOUND", "绑定的通知渠道不存在")


def _build_pipeline_model(project_id: int, auth: AuthContext, req: PipelineCreate, tz_name: str, requires_approval: bool) -> Pipeline:
    return Pipeline(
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
        schedule_timezone=tz_name,
        schedule_branch=req.schedule_branch.strip(),
        schedule_environment_id=req.schedule_environment_id,
        schedule_overlap_policy=req.schedule_overlap_policy,
        schedule_misfire_grace_seconds=req.schedule_misfire_grace_seconds,
        schedule_service_user_id=req.schedule_service_user_id or auth.user_id,
        notify_webhook_url=req.notify_webhook_url,
        notify_channel_id=req.notify_channel_id,
        notify_on_events=req.notify_on_events,
        notify_mention_all=req.notify_mention_all,
        report_share_ttl_hours=req.report_share_ttl_hours,
        description=req.description,
        created_by=auth.user_id,
    )


class PipelineDefinitionService:
    """流水线草稿、校验、版本管理、发布与定时同步服务。"""

    @staticmethod
    def list_pipelines(db: Session, auth: AuthContext, project_id: int) -> list[PipelineOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(select(Pipeline).where(Pipeline.project_id == project_id).order_by(Pipeline.id.desc())).all()
        return [_to_pipeline_out(p) for p in rows]

    @staticmethod
    def get_pipeline(db: Session, auth: AuthContext, project_id: int, pipeline_id: int) -> PipelineOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        pipe = db.scalar(select(Pipeline).where(Pipeline.id == pipeline_id, Pipeline.project_id == project_id))
        if pipe is None:
            raise AppError(404, "PIPELINE_NOT_FOUND", "流水线不存在")
        return _to_pipeline_out(pipe)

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

        _validate_pipeline_bindings(
            db,
            project_id,
            require_source=req.schedule_enabled,
            local_project_id=req.local_project_id,
            repository_id=req.repository_id,
            environment_id=req.schedule_environment_id,
            notify_channel_id=req.notify_channel_id,
        )
        tz_name = resolve_timezone(req.schedule_timezone).key
        if req.schedule_enabled and not req.schedule_cron.strip():
            raise AppError(400, "SCHEDULE_CRON_REQUIRED", "启用定时构建前请输入 Cron 表达式")
        if req.schedule_cron.strip():
            validate_cron_expression(req.schedule_cron, tz_name)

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

        pipe = _build_pipeline_model(project_id, auth, req, tz_name, requires_approval)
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
        pipe = db.scalar(
            select(Pipeline).where(Pipeline.id == pipeline_id, Pipeline.project_id == project_id).with_for_update()
        )
        if pipe is None:
            raise AppError(404, "PIPELINE_NOT_FOUND", "流水线不存在")
        if pipe.status == "archived":
            raise AppError(409, "PIPELINE_ARCHIVED", "流水线已归档，请先恢复再编辑")

        updates = body.model_dump(exclude_unset=True)
        change_note = str(updates.pop("change_note", "") or "更新草稿")
        _validate_pipeline_bindings(
            db,
            project_id,
            require_source=pipe.status == "published" or bool(updates.get("schedule_enabled", pipe.schedule_enabled)),
            local_project_id=updates.get("local_project_id", pipe.local_project_id),
            repository_id=updates.get("repository_id", pipe.repository_id),
            environment_id=updates.get("schedule_environment_id"),
            notify_channel_id=updates.get("notify_channel_id"),
        )
        effective_tz = resolve_timezone(updates.get("schedule_timezone") or pipe.schedule_timezone or "UTC").key
        if "schedule_timezone" in updates:
            updates["schedule_timezone"] = effective_tz
        effective_cron = str(updates.get("schedule_cron", pipe.schedule_cron) or "").strip()
        if updates.get("schedule_enabled", pipe.schedule_enabled) and not effective_cron:
            raise AppError(400, "SCHEDULE_CRON_REQUIRED", "启用定时构建前请输入 Cron 表达式")
        if "schedule_cron" in updates:
            updates["schedule_cron"] = effective_cron
        if effective_cron and ("schedule_cron" in updates or "schedule_timezone" in updates or updates.get("schedule_enabled")):
            validate_cron_expression(effective_cron, effective_tz)

        schedule_changed = any(k in updates for k in _SCHEDULE_REVISION_FIELDS)
        definition_changed = any(k in updates for k in ("definition_format", "definition_yaml", "definition_json"))
        for k, v in updates.items():
            setattr(pipe, k, v)
        if schedule_changed:
            pipe.schedule_revision = int(pipe.schedule_revision or 1) + 1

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
        return _to_pipeline_out(pipe)

    @staticmethod
    def publish_pipeline(
        db: Session, auth: AuthContext, project_id: int, pipeline_id: int, body: PipelinePublishRequest
    ) -> PipelineOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        pipe = db.scalar(
            select(Pipeline).where(Pipeline.id == pipeline_id, Pipeline.project_id == project_id).with_for_update()
        )
        if pipe is None:
            raise AppError(404, "PIPELINE_NOT_FOUND", "流水线不存在")
        if pipe.status == "archived":
            raise AppError(409, "PIPELINE_ARCHIVED", "流水线已归档，请先恢复再发布")

        _validate_pipeline_bindings(
            db, project_id, require_source=True,
            local_project_id=pipe.local_project_id, repository_id=pipe.repository_id,
        )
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
            db.add(
                PipelineVersion(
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
            )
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
        return _to_pipeline_out(pipe)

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

    @staticmethod
    def _sync_schedule(_pipe: Pipeline) -> None:
        """API 进程不再注册本地 APScheduler 回调，由独立主控 scheduler_entry 统一拉取同步。"""
        return None
