"""流水线触发执行、从失败步骤重跑、运行历史与步骤日志查询服务。"""
from __future__ import annotations

from datetime import UTC, datetime, time
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.automation.dag import (
    ValidatedPipelineDAG,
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
from app.modules.automation.schemas import (
    PipelineRerunRequest,
    PipelineRunOut,
    PipelineStepRunOut,
    PipelineStepSpec,
    PipelineTriggerRequest,
)
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import Job
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.system.service import record_audit


def _escape_like(keyword: str) -> str:
    escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _parse_date_bound(raw: str | None, *, end_of_day: bool) -> datetime | None:
    if not raw or not raw.strip():
        return None
    text = raw.strip()
    try:
        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            parsed_date = datetime.strptime(text, "%Y-%m-%d").date()
            return datetime.combine(parsed_date, time.max if end_of_day else time.min, tzinfo=UTC)
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except ValueError as exc:
        raise AppError(422, "INVALID_DATE_FILTER", f"日期筛选格式无效：{raw}") from exc


def to_pipeline_run_out_batch(db: Session, runs: list[PipelineRun]) -> list[PipelineRunOut]:
    """批量组装 PipelineRunOut（固定查询次数，避免分页列表 N+1）。"""
    if not runs:
        return []
    run_ids = [r.id for r in runs]
    pipe_ids = list({r.pipeline_id for r in runs})
    pipe_names = dict(db.execute(select(Pipeline.id, Pipeline.name).where(Pipeline.id.in_(pipe_ids))).all())
    steps_by_run: dict[int, list[PipelineStepRunOut]] = {rid: [] for rid in run_ids}
    for s in db.scalars(
        select(PipelineStepRun).where(PipelineStepRun.pipeline_run_id.in_(run_ids)).order_by(PipelineStepRun.id.asc())
    ).all():
        steps_by_run[s.pipeline_run_id].append(PipelineStepRunOut.model_validate(s))
    result: list[PipelineRunOut] = []
    for run in runs:
        out = PipelineRunOut.model_validate(run)
        out.pipeline_name = str(pipe_names.get(run.pipeline_id) or "")
        out.steps = steps_by_run.get(run.id, [])
        result.append(out)
    return result


def to_pipeline_run_out(db: Session, run: PipelineRun) -> PipelineRunOut:
    return to_pipeline_run_out_batch(db, [run])[0]


def _load_version_dag(
    db: Session, pipe: Pipeline, version_num: int
) -> tuple[str, str, Any, list[PipelineStepSpec], ValidatedPipelineDAG]:
    ver = db.scalar(
        select(PipelineVersion).where(PipelineVersion.pipeline_id == pipe.id, PipelineVersion.version_number == version_num)
    )
    def_format = ver.definition_format if ver else pipe.definition_format
    def_yaml = ver.definition_yaml if ver else pipe.definition_yaml
    def_json = ver.definition_json if ver else pipe.definition_json
    steps = parse_pipeline_definition(definition_format=def_format, definition_yaml=def_yaml, definition_json=def_json)
    return def_format, def_yaml, def_json, steps, validate_pipeline_dag(steps)


def _populate_step_runs_and_payload(
    db: Session, *, pipe_id: int, p_run_id: int, test_run_id: int, job: Job, steps: list[PipelineStepSpec],
    def_format: str, def_yaml: str, def_json: Any, rerun_keys: set[str] | None, carried_outputs: dict[str, dict[str, Any]] | None,
) -> None:
    outputs = carried_outputs or {}
    for step in steps:
        reused = rerun_keys is not None and step.id not in rerun_keys
        db.add(PipelineStepRun(
            pipeline_run_id=p_run_id, step_key=step.id, name=step.name or step.id,
            command="",
            depends_on=list(step.depends_on), status="succeeded" if reused else "queued",
            output_vars=outputs.get(step.id, {}) if reused else {}, error_message="复用前次成功结果" if reused else "",
        ))
    payload: dict[str, Any] = {
        "pipeline_id": pipe_id, "pipeline_run_id": p_run_id, "test_run_id": test_run_id,
        "definition_format": def_format, "definition_yaml": def_yaml, "definition_json": def_json,
    }
    if rerun_keys is not None:
        payload["rerun_step_keys"] = sorted(rerun_keys)
        payload["carried_outputs"] = outputs
    job.payload = payload


def _create_pipeline_run_records(
    db: Session, *, org_id: int, project_id: int, pipe: Pipeline, local_project_id: int | None,
    job: Job, user_id: int | None, version_num: int, run_name: str, trigger_source: str, branch: str,
    environment_id: int | None = None, repository_id: int | None = None, requested_commit_sha: str = "",
    schedule_occurrence_key: str | None = None, scheduled_for: Any = None,
    merged_params: dict[str, Any], steps: list[PipelineStepSpec], def_format: str, def_yaml: str, def_json: Any,
    parent_run_id: int | None = None, rerun_keys: set[str] | None = None, carried_outputs: dict[str, dict[str, Any]] | None = None,
) -> PipelineRun:
    test_run = ExecutionService.create_run(
        db, org_id=org_id, project_id=project_id, run_type="pipeline", name=run_name, user_id=user_id, job_id=job.id
    )
    p_run = PipelineRun(
        project_id=project_id, pipeline_id=pipe.id, local_project_id=local_project_id,
        environment_id=environment_id, repository_id=repository_id, job_id=job.id, test_run_id=test_run.id,
        version_number=version_num, trigger_source=trigger_source, parent_run_id=parent_run_id,
        branch=branch, requested_commit_sha=requested_commit_sha,
        schedule_occurrence_key=schedule_occurrence_key, scheduled_for=scheduled_for,
        params_json=merged_params, status=job.status, triggered_by=user_id,
    )
    db.add(p_run)
    db.flush()
    _populate_step_runs_and_payload(
        db, pipe_id=pipe.id, p_run_id=p_run.id, test_run_id=test_run.id, job=job,
        steps=steps, def_format=def_format, def_yaml=def_yaml, def_json=def_json,
        rerun_keys=rerun_keys, carried_outputs=carried_outputs,
    )
    return p_run


def _resolve_trigger_branch_and_env(db: Session, pipe: Pipeline, req: PipelineTriggerRequest) -> tuple[str, int | None]:
    repo = db.get(GitRepository, pipe.repository_id) if pipe.repository_id else None
    local_proj = db.get(LocalProject, pipe.local_project_id) if pipe.local_project_id else None
    branch = (
        req.branch.strip()
        or (pipe.schedule_branch or "").strip()
        or (repo.default_branch if repo else "")
        or (local_proj.default_branch if local_proj else "")
        or "main"
    )
    env_id = req.environment_id if req.environment_id is not None else pipe.schedule_environment_id
    return branch, env_id


class PipelineRunService:
    """流水线触发、重跑、历史与日志查询服务。"""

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
        if pipe.status == "archived":
            raise AppError(409, "PIPELINE_ARCHIVED", "流水线已归档，不再接受新的触发；如需运行请先恢复")
        if pipe.local_project_id is None and pipe.repository_id is None:
            raise AppError(400, "LOCAL_PROJECT_REQUIRED", "请先为流水线绑定授权本地项目工作区或远端 Git 仓库")

        if req.schedule_occurrence_key:
            existing_occ = db.scalar(select(PipelineRun).where(PipelineRun.schedule_occurrence_key == req.schedule_occurrence_key))
            if existing_occ is not None:
                return to_pipeline_run_out(db, existing_occ)

        effective_branch, effective_env_id = _resolve_trigger_branch_and_env(db, pipe, req)
        version_num = pipe.current_version if req.use_draft or not pipe.published_version else pipe.published_version
        def_format, def_yaml, def_json, steps, dag = _load_version_dag(db, pipe, version_num)

        job, deduplicated = execution_engine.submit_job(
            db, org_id=org_id, project_id=project_id, job_type="pipeline", user_id=auth.user_id, payload={},
            priority=req.priority, depends_on_job_ids=req.depends_on_job_ids,
            idempotency_key=req.idempotency_key or req.schedule_occurrence_key,
            is_idempotent=pipe.is_idempotent, max_retries=pipe.max_retries, timeout_seconds=pipe.timeout_seconds,
            require_approval=bool(pipe.require_approval or dag.requires_approval),
            auto_dispatch=False, commit=False,
        )
        if deduplicated:
            existing_run = db.scalar(select(PipelineRun).where(PipelineRun.job_id == job.id))
            if existing_run is not None:
                return to_pipeline_run_out(db, existing_run)

        p_run = _create_pipeline_run_records(
            db, org_id=org_id, project_id=project_id, pipe=pipe, local_project_id=pipe.local_project_id,
            job=job, user_id=auth.user_id, version_num=version_num, run_name=f"{pipe.name} v{version_num} ({effective_branch})",
            trigger_source=req.trigger_source, branch=effective_branch, environment_id=effective_env_id,
            repository_id=pipe.repository_id, requested_commit_sha=req.requested_commit_sha.strip(),
            schedule_occurrence_key=req.schedule_occurrence_key, scheduled_for=req.scheduled_for,
            merged_params={**(pipe.default_params or {}), **(req.params or {})},
            steps=steps, def_format=def_format, def_yaml=def_yaml, def_json=def_json,
        )
        record_audit(
            db, action="pipeline.trigger", resource_type="pipeline_run", resource_id=p_run.id,
            summary=f"触发本地流水线：{pipe.name}（Job #{job.id}，来源={req.trigger_source}）",
            actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
        )
        db.commit()
        db.refresh(p_run)
        if job.status == "queued":
            execution_engine.dispatch_pending_jobs()
        return to_pipeline_run_out(db, p_run)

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
        p_run = PipelineRunService.trigger_pipeline_run(
            db,
            auth,
            project_id,
            pipeline_id,
            PipelineTriggerRequest(branch=branch, params=params or {}, trigger_source="agent"),
        )
        return ExecutionService.get_run(db, auth, project_id, p_run.test_run_id)

    @staticmethod
    def rerun_from_failed(
        db: Session, auth: AuthContext, project_id: int, pipeline_run_id: int, req: PipelineRerunRequest
    ) -> PipelineRunOut:
        """从失败步骤重新执行：跳过前次已成功步骤，仅重跑失败步骤及其下游依赖。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        prev_run = db.scalar(select(PipelineRun).where(PipelineRun.id == pipeline_run_id, PipelineRun.project_id == project_id))
        if prev_run is None:
            raise AppError(404, "PIPELINE_RUN_NOT_FOUND", "历史执行记录不存在")
        pipe = db.get(Pipeline, prev_run.pipeline_id)
        if pipe is None:
            raise AppError(404, "PIPELINE_NOT_FOUND", "流水线不存在")

        def_format, def_yaml, def_json, steps, dag = _load_version_dag(db, pipe, prev_run.version_number)
        prev_steps = db.scalars(select(PipelineStepRun).where(PipelineStepRun.pipeline_run_id == prev_run.id)).all()
        carried_outputs = {s.step_key: dict(s.output_vars or {}) for s in prev_steps if s.status == "succeeded"}
        rerun_keys = compute_rerun_step_keys(dag, {s.step_key: s.status for s in prev_steps})
        if not rerun_keys:
            raise AppError(400, "NO_FAILED_STEPS", "前次执行所有步骤均已成功，无需从失败步骤重跑")

        job, _ = execution_engine.submit_job(
            db, org_id=org_id, project_id=project_id, job_type="pipeline", user_id=auth.user_id, payload={},
            priority=req.priority, is_idempotent=pipe.is_idempotent, max_retries=pipe.max_retries,
            timeout_seconds=pipe.timeout_seconds, require_approval=bool(pipe.require_approval or dag.requires_approval),
            auto_dispatch=False, commit=False,
        )
        pinned_sha = "" if req.use_latest_commit else (prev_run.resolved_commit_sha or prev_run.requested_commit_sha or "")
        new_run = _create_pipeline_run_records(
            db, org_id=org_id, project_id=project_id, pipe=pipe, local_project_id=prev_run.local_project_id,
            job=job, user_id=auth.user_id, version_num=prev_run.version_number,
            run_name=f"{pipe.name} v{prev_run.version_number} 重跑 (#{prev_run.id})", trigger_source="rerun",
            branch=prev_run.branch, environment_id=prev_run.environment_id,
            repository_id=prev_run.repository_id or pipe.repository_id, requested_commit_sha=pinned_sha,
            merged_params={**(prev_run.params_json or {}), **(req.params or {})}, steps=steps,
            def_format=def_format, def_yaml=def_yaml, def_json=def_json, parent_run_id=prev_run.id,
            rerun_keys=rerun_keys, carried_outputs=carried_outputs,
        )
        db.commit()
        db.refresh(new_run)
        if job.status == "queued":
            execution_engine.dispatch_pending_jobs()
        return to_pipeline_run_out(db, new_run)

    @staticmethod
    def list_pipeline_runs(
        db: Session, auth: AuthContext, project_id: int, pipeline_id: int | None = None, *, limit: int = 50
    ) -> list[PipelineRunOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(PipelineRun).where(PipelineRun.project_id == project_id)
        if pipeline_id is not None:
            stmt = stmt.where(PipelineRun.pipeline_id == pipeline_id)
        rows = list(db.scalars(stmt.order_by(PipelineRun.created_at.desc(), PipelineRun.id.desc()).limit(limit)).all())
        return to_pipeline_run_out_batch(db, rows)

    @staticmethod
    def list_pipeline_runs_paged(
        db: Session, auth: AuthContext, project_id: int, *,
        page: int = 1, page_size: int = 20, pipeline_id: int | None = None,
        status: str | None = None, date_from: str | None = None,
        date_to: str | None = None, keyword: str | None = None,
    ) -> PaginatedResponse[PipelineRunOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(PipelineRun).where(PipelineRun.project_id == project_id)
        if pipeline_id is not None:
            stmt = stmt.where(PipelineRun.pipeline_id == pipeline_id)
        if status and status.strip():
            statuses = [s.strip() for s in status.split(",") if s.strip()]
            stmt = stmt.where(PipelineRun.status.in_(statuses) if len(statuses) > 1 else PipelineRun.status == statuses[0])
        start_dt, end_dt = _parse_date_bound(date_from, end_of_day=False), _parse_date_bound(date_to, end_of_day=True)
        if start_dt is not None:
            stmt = stmt.where(PipelineRun.created_at >= start_dt)
        if end_dt is not None:
            stmt = stmt.where(PipelineRun.created_at <= end_dt)
        if keyword and keyword.strip():
            pat = _escape_like(keyword.strip())
            pipe_ids = select(Pipeline.id).where(Pipeline.project_id == project_id, Pipeline.name.ilike(pat, escape="\\"))
            stmt = stmt.where(or_(
                PipelineRun.branch.ilike(pat, escape="\\"),
                PipelineRun.error_message.ilike(pat, escape="\\"),
                PipelineRun.trigger_source.ilike(pat, escape="\\"),
                PipelineRun.pipeline_id.in_(pipe_ids),
            ))
        total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
        rows = list(db.scalars(
            stmt.order_by(PipelineRun.created_at.desc(), PipelineRun.id.desc()).offset((page - 1) * page_size).limit(page_size)
        ).all())
        return PaginatedResponse(items=to_pipeline_run_out_batch(db, rows), total=total, page=page, page_size=page_size)

    @staticmethod
    def get_pipeline_run(db: Session, auth: AuthContext, project_id: int, pipeline_run_id: int) -> PipelineRunOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        run = db.scalar(
            select(PipelineRun).where(PipelineRun.id == pipeline_run_id, PipelineRun.project_id == project_id)
        )
        if run is None:
            raise AppError(404, "PIPELINE_RUN_NOT_FOUND", "流水线执行记录不存在")
        job = db.get(Job, run.job_id)
        if job is not None and run.status != job.status:
            if job.status in {"queued", "waiting_approval"}:
                run.status = job.status
                db.commit()
            elif job.status == "cancelled":
                from app.modules.automation.schedule_dispatcher import reconcile_pipeline_run_with_terminal_job

                if reconcile_pipeline_run_with_terminal_job(db, run, job):
                    db.commit()
        return to_pipeline_run_out(db, run)

    @staticmethod
    def get_step_log_page(
        db: Session, auth: AuthContext, project_id: int, pipeline_run_id: int, step_key: str,
        *, offset: int = 0, limit_bytes: int = 32768, attempt: int | None = None,
    ) -> dict[str, Any]:
        require_project_role(db, auth, project_id, min_role="viewer")
        run = db.scalar(select(PipelineRun).where(PipelineRun.id == pipeline_run_id, PipelineRun.project_id == project_id))
        if run is None:
            raise AppError(404, "PIPELINE_RUN_NOT_FOUND", "流水线执行记录不存在")
        step = db.scalar(
            select(PipelineStepRun).where(
                PipelineStepRun.pipeline_run_id == pipeline_run_id, PipelineStepRun.step_key == step_key
            )
        )
        if step is None:
            raise AppError(404, "STEP_NOT_FOUND", "流水线步骤不存在")
        path, _ = resolve_step_log(step, project_id, attempt)
        if not path:
            return {"offset": 0, "next_offset": 0, "total_bytes": 0, "has_more": False, "content": ""}
        return read_log_page(path, offset=offset, limit_bytes=limit_bytes)


def resolve_step_log(step: PipelineStepRun, project_id: int, attempt: int | None) -> tuple[str, bool]:
    """旧记录沿用步骤日志。指定尝试时禁止回退到其他尝试。"""
    if attempt is None:
        path, status = step.log_storage_path, step.status
    else:
        entry = next((item for item in step.attempts if item["attempt"] == attempt), None)
        if not entry:
            raise AppError(404, "ATTEMPT_NOT_FOUND", "执行尝试不存在")
        path, status = entry.get("log_storage_path", ""), entry["status"]
    if path:
        from app.core.storage import get_storage_root, resolve_artifact_path

        root = get_storage_root() / f"project_{project_id}" / "log"
        if not resolve_artifact_path(path).is_relative_to(root):
            raise AppError(404, "LOG_NOT_FOUND", "日志不存在")
    return path, status not in {"running", "queued"}
