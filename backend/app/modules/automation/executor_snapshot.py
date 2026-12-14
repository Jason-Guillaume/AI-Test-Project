"""流水线作业执行快照加载与检出失败收口辅助模块。"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.core.crypto import decrypt_secret
from app.core.database import SessionLocal
from app.modules.automation.git_checkout import GitAuthBundle, parse_credential_payload
from app.modules.automation.models import GitRepository, LocalProject, Pipeline, PipelineRun
from app.modules.automation.workspace import validate_authorized_path
from app.modules.execution.engine import ExecutionContext, JobExecutionOutcome, execution_engine
from app.modules.execution.models import Job, TestRun
from app.modules.execution.service import ExecutionService
from app.modules.projects.models import AuthorizedTarget, Credential, Environment


@dataclass(slots=True)
class PipelineJobSnapshot:
    """后台执行流水线作业所需的只读上下文快照。"""

    project_id: int
    pipeline_id: int
    pipeline_run_id: int
    test_run_id: int
    environment_id: int | None
    triggered_by: int | None
    definition_format: str
    definition_yaml: str
    definition_json: Any
    rerun_step_keys: set[str]
    carried_outputs: dict[str, dict[str, Any]]
    fail_fast: bool
    params: dict[str, Any]
    base_env: dict[str, str]
    secret_env: dict[str, str]
    runtime_cfg: dict[str, Any]
    project_artifact_globs: list[str]
    source_root: Path | None
    repo_url: str
    branch: str
    requested_commit_sha: str
    git_auth: GitAuthBundle
    authorized_git_hosts: set[str]
    max_cpu_seconds: int | None
    max_memory_mb: int | None


def load_secret_env(local_project: LocalProject | None) -> dict[str, str]:
    if local_project is None or not local_project.secret_env_encrypted:
        return {}
    try:
        raw = decrypt_secret(local_project.secret_env_encrypted)
        data = json.loads(raw)
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def load_git_auth(db, repo: GitRepository | None) -> GitAuthBundle:
    if repo is None or not repo.credential_id:
        return GitAuthBundle()
    cred = db.get(Credential, repo.credential_id)
    if cred is None or cred.project_id != repo.project_id:
        return GitAuthBundle()
    try:
        return parse_credential_payload(cred.kind, decrypt_secret(cred.encrypted_value))
    except Exception:  # noqa: BLE001
        return GitAuthBundle()


def _merge_environment_vars(db, project_id: int, env_id: int | None, base_env: dict[str, str]) -> None:
    if not env_id:
        return
    env_obj = db.get(Environment, env_id)
    if env_obj is None or env_obj.project_id != project_id:
        return
    base_env.setdefault("ATP_ENV_NAME", env_obj.name)
    if env_obj.base_url:
        base_env.setdefault("ATP_ENV_BASE_URL", env_obj.base_url)
    for ek, ev in (env_obj.variables or {}).items():
        base_env.setdefault(str(ek), str(ev))


def check_claim(db, ctx: ExecutionContext) -> Job:
    """持锁核对所有权，允许仍持有租约的执行器写入取消结果。"""
    job = db.get(Job, ctx.job_id, with_for_update=True, populate_existing=True)
    if (not job or job.project_id != ctx.project_id or job.status != "running"
            or job.claim_token != ctx.claim_token or job.attempt_no != ctx.attempt_no):
        raise RuntimeError("流水线执行权已失效")
    return job


def load_job_snapshot(ctx: ExecutionContext) -> tuple[PipelineJobSnapshot | None, str]:
    """从数据库装载流水线执行快照，并将 PipelineRun 状态更新为 running。"""
    with SessionLocal() as db:
        job = check_claim(db, ctx)
        pipeline_run_id = int((job.payload or {}).get("pipeline_run_id") or 0)
        p_run = db.get(PipelineRun, pipeline_run_id, with_for_update=True)
        if (not p_run or p_run.job_id != job.id or p_run.project_id != ctx.project_id
                or p_run.status not in {"queued", "running", "waiting_approval"}):
            return None, "流水线执行记录不存在"
        pipeline = db.get(Pipeline, p_run.pipeline_id)
        if pipeline is None:
            return None, "流水线定义不存在"
        local_proj = db.get(LocalProject, p_run.local_project_id) if p_run.local_project_id else None
        repo_id = p_run.repository_id or pipeline.repository_id
        repo = db.get(GitRepository, repo_id) if repo_id else None
        repo_url = (repo.repo_url if repo else "") or (local_proj.remote_git_url if local_proj else "")
        if local_proj is None and not repo_url.strip():
            return None, "流水线未绑定授权本地项目工作区或远端 Git 仓库"

        quota = execution_engine.get_or_default_quota(db, job.project_id)
        source_root = validate_authorized_path(local_proj.root_path, must_exist=True) if local_proj else None
        base_env = {str(k): str(v) for k, v in (local_proj.env_vars or {}).items()} if local_proj else {}
        _merge_environment_vars(db, job.project_id, p_run.environment_id, base_env)
        auth_hosts = set(
            db.scalars(select(AuthorizedTarget.host).where(AuthorizedTarget.project_id == job.project_id)).all()
        )
        payload = job.payload or {}
        default_branch = (repo.default_branch if repo else "") or (local_proj.default_branch if local_proj else "") or "main"
        snapshot = PipelineJobSnapshot(
            project_id=job.project_id,
            pipeline_id=pipeline.id,
            pipeline_run_id=pipeline_run_id,
            test_run_id=p_run.test_run_id,
            environment_id=p_run.environment_id,
            triggered_by=p_run.triggered_by,
            definition_format=str(payload.get("definition_format") or pipeline.definition_format),
            definition_yaml=str(payload.get("definition_yaml") or pipeline.definition_yaml),
            definition_json=payload.get("definition_json") or pipeline.definition_json,
            rerun_step_keys=set(payload.get("rerun_step_keys") or []),
            carried_outputs=dict(payload.get("carried_outputs") or {}),
            fail_fast=bool(pipeline.fail_fast),
            params=dict(p_run.params_json or {}),
            base_env=base_env,
            secret_env=load_secret_env(local_proj),
            runtime_cfg=dict(local_proj.runtime_config or {}) if local_proj else {},
            project_artifact_globs=list(local_proj.artifact_globs or []) if local_proj else [],
            source_root=source_root,
            repo_url=repo_url.strip(),
            branch=p_run.branch or default_branch,
            requested_commit_sha=p_run.requested_commit_sha or "",
            git_auth=load_git_auth(db, repo),
            authorized_git_hosts=auth_hosts,
            max_cpu_seconds=quota.max_cpu_seconds,
            max_memory_mb=quota.max_memory_mb,
        )
        p_run.status = "running"
        p_run.started_at = datetime.now(UTC)
        db.commit()
        return snapshot, ""


def fail_checkout(ctx: ExecutionContext, snap: PipelineJobSnapshot, err_msg: str, total_duration_ms: int) -> JobExecutionOutcome:
    """代码检出失败时的显式收口（严禁静默回退旧代码）。"""
    with SessionLocal() as db:
        check_claim(db, ctx)
        p_run = db.get(PipelineRun, snap.pipeline_run_id, with_for_update=True)
        t_run = db.get(TestRun, snap.test_run_id, with_for_update=True)
        if p_run and p_run.job_id == ctx.job_id and p_run.status == "running":
            p_run.status = "failed"
            p_run.error_message = err_msg[:2000]
            p_run.duration_ms = total_duration_ms
            p_run.finished_at = datetime.now(UTC)
        if t_run and t_run.job_id == ctx.job_id and not t_run.finished_at:
            ExecutionService.finalize_run(
                db,
                t_run,
                override_status="failed",
                override_duration_ms=total_duration_ms,
                summary_extra={"pipeline_run_id": snap.pipeline_run_id, "checkout_error": err_msg[:1000]},
            )
        db.commit()
    return JobExecutionOutcome(
        status="failed",
        error_message=err_msg[:2000],
        result_summary={
            "pipeline_run_id": snap.pipeline_run_id,
            "test_run_id": snap.test_run_id,
            "checkout_failed": True,
        },
    )
