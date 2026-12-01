"""流水线定义、DAG 校验、草稿版本管理与发布服务。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.automation.dag import parse_pipeline_definition, validate_pipeline_dag
from app.modules.automation.models import LocalProject, Pipeline, PipelineVersion
from app.modules.automation.scheduler import pipeline_scheduler, validate_cron_expression
from app.modules.automation.schemas import (
    PipelineCreate,
    PipelineOut,
    PipelinePublishRequest,
    PipelineTriggerRequest,
    PipelineUpdate,
    PipelineValidateResponse,
    PipelineVersionOut,
)
from app.modules.system.service import record_audit


class PipelineDefinitionService:
    """流水线草稿、校验、版本管理、发布与定时同步服务。"""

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
        PipelineDefinitionService._sync_schedule(pipe)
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
        PipelineDefinitionService._sync_schedule(pipe)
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

    @staticmethod
    def _sync_schedule(pipe: Pipeline) -> None:
        if pipe.status != "published" or not pipe.schedule_enabled or not pipe.schedule_cron:
            pipeline_scheduler.remove_pipeline_schedule(pipe.id)
            return

        def _scheduled_callback(pid: int) -> None:
            from app.core.database import SessionLocal
            from app.modules.automation.pipeline_run_service import PipelineRunService

            with SessionLocal() as sdb:
                p = sdb.get(Pipeline, pid)
                if p is None or p.status != "published" or not p.schedule_enabled:
                    return
                sys_auth = AuthContext(user_id=p.created_by or 1, username="scheduler", is_admin=True)
                PipelineRunService.trigger_pipeline_run(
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
