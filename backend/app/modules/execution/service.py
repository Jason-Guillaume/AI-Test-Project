"""全平台唯一统一执行服务（Job / JobEvent / ProjectExecutionQuota / TestRun / TestResult / Artifact）。

作为面向其他业务模块、Agent 工具与 REST/SSE 路由的稳定公共门面。
"""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any, AsyncIterator

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.core.storage import resolve_artifact_path, save_artifact_bytes
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import (
    TERMINAL_JOB_STATUSES,
    Artifact,
    Job,
    JobEvent,
    ProjectExecutionQuota,
    TestResult,
    TestRun,
)
from app.modules.execution.schemas import (
    ArtifactOut,
    JobApprovalRequest,
    JobEventOut,
    JobOut,
    JobSubmitRequest,
    ProjectQuotaOut,
    ProjectQuotaUpdate,
    TestResultOut,
    TestRunOut,
)
from app.modules.system.service import record_audit


class ExecutionService:
    """统一任务生命周期、调度编排、测试运行汇总、配额与产物托管公共服务。"""

    # ─── 兼容同步内联模块的辅助接口（API/场景/计划/安全模块共用） ───────────

    @staticmethod
    def create_job(
        db: Session,
        *,
        org_id: int,
        project_id: int,
        job_type: str,
        user_id: int | None,
        payload: dict | None = None,
        idempotency_key: str | None = None,
        is_idempotent: bool = True,
        max_retries: int = 0,
        timeout_seconds: int = 300,
    ) -> Job:
        # 幂等键去重：相同 idempotency_key 直接返回已有任务，防止重复触发
        if idempotency_key:
            existing = db.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
            if existing is not None:
                return existing

        # 非幂等操作强制不允许自动重试，防止产生副作用重复提交
        safe_retries = max_retries if is_idempotent else 0
        now = datetime.now(UTC)
        job = Job(
            organization_id=org_id,
            project_id=project_id,
            job_type=job_type,
            status="running",
            idempotency_key=idempotency_key,
            is_idempotent=is_idempotent,
            max_retries=safe_retries,
            timeout_seconds=timeout_seconds,
            payload=payload or {},
            progress=0,
            triggered_by=user_id,
            started_at=now,
            heartbeat_at=now,
        )
        db.add(job)
        db.flush()
        execution_engine.record_event(
            db,
            job_id=job.id,
            project_id=project_id,
            event_type="job.started",
            message=f"同步任务 #{job.id} ({job_type}) 开始执行",
            progress=0,
        )
        return job

    @staticmethod
    def finish_job(db: Session, job: Job, *, status: str, error_message: str = "") -> None:
        normalized = "timed_out" if status == "timeout" else status
        job.status = normalized
        job.progress = 100
        job.error_message = error_message
        job.finished_at = datetime.now(UTC)
        job.lease_expires_at = None
        execution_engine.record_event(
            db,
            job_id=job.id,
            project_id=job.project_id,
            event_type=f"job.{normalized}",
            message=error_message or f"任务结束：{normalized}",
            progress=100,
        )
        db.flush()
        if status in {"failed", "timeout"}:
            from app.modules.notifications.notification_service import NotificationService

            NotificationService.dispatch_event_safe(
                project_id=job.project_id,
                event_type="job_failed",
                title=f"执行任务失败：#{job.id}（{job.job_type}）",
                content=f"任务状态：{status}；失败原因：{error_message or '未提供错误详情'}",
                resource_type="job",
                resource_id=job.id,
            )

    # ─── 新原生异步调度公共接口（供 REST API、流水线与 Agent 工具调用） ─────

    @staticmethod
    def submit_job(
        db: Session,
        auth: AuthContext,
        project_id: int,
        req: JobSubmitRequest,
        *,
        auto_dispatch: bool = True,
    ) -> JobOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        job, deduplicated = execution_engine.submit_job(
            db,
            org_id=org_id,
            project_id=project_id,
            job_type=req.job_type,
            user_id=auth.user_id,
            payload=req.payload,
            priority=req.priority,
            concurrency_key=req.concurrency_key,
            depends_on_job_ids=req.depends_on_job_ids,
            idempotency_key=req.idempotency_key,
            is_idempotent=req.is_idempotent,
            max_retries=req.max_retries,
            timeout_seconds=req.timeout_seconds,
            lease_seconds=req.lease_seconds,
            require_approval=req.require_approval,
            auto_dispatch=auto_dispatch,
        )
        if not deduplicated:
            record_audit(
                db,
                action="job.submit",
                resource_type="job",
                resource_id=job.id,
                summary=f"提交任务 #{job.id}（{job.job_type}，状态={job.status}）",
                actor_user_id=auth.user_id,
                actor_username=auth.username,
                organization_id=org_id,
                project_id=project_id,
            )
            db.commit()
        return JobOut.model_validate(job)

    @staticmethod
    def get_job(db: Session, auth: AuthContext, project_id: int, job_id: int) -> JobOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        job = db.scalar(select(Job).where(Job.id == job_id, Job.project_id == project_id))
        if job is None:
            raise AppError(404, "JOB_NOT_FOUND", "任务不存在")
        return JobOut.model_validate(job)

    @staticmethod
    def list_jobs(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        page: int,
        page_size: int,
        status: str | None = None,
        job_type: str | None = None,
    ) -> PaginatedResponse[JobOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(Job).where(Job.project_id == project_id)
        if status:
            stmt = stmt.where(Job.status == status)
        if job_type:
            stmt = stmt.where(Job.job_type == job_type)
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(stmt.order_by(Job.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
        return PaginatedResponse(items=[JobOut.model_validate(j) for j in rows], total=total, page=page, page_size=page_size)

    @staticmethod
    def cancel_job(db: Session, auth: AuthContext, project_id: int, job_id: int) -> JobOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        job = execution_engine.request_cancel_job(
            db,
            project_id=project_id,
            job_id=job_id,
            reason=f"用户 {auth.username} 取消任务",
        )
        record_audit(
            db,
            action="job.cancel",
            resource_type="job",
            resource_id=job.id,
            summary=f"取消任务 #{job.id}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(job)
        return JobOut.model_validate(job)

    @staticmethod
    def approve_job(
        db: Session,
        auth: AuthContext,
        project_id: int,
        job_id: int,
        body: JobApprovalRequest,
    ) -> JobOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        job = execution_engine.decide_approval(
            db,
            project_id=project_id,
            job_id=job_id,
            approver_id=auth.user_id,
            decision=body.decision,
            comment=body.comment,
        )
        record_audit(
            db,
            action=f"job.approval.{body.decision}",
            resource_type="job",
            resource_id=job.id,
            summary=f"任务 #{job.id} 审批结果：{body.decision}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(job)
        return JobOut.model_validate(job)

    @staticmethod
    def list_job_events(
        db: Session,
        auth: AuthContext,
        project_id: int,
        job_id: int,
        *,
        after_id: int = 0,
        limit: int = 200,
    ) -> list[JobEventOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        job = db.scalar(select(Job).where(Job.id == job_id, Job.project_id == project_id))
        if job is None:
            raise AppError(404, "JOB_NOT_FOUND", "任务不存在")
        rows = db.scalars(
            select(JobEvent)
            .where(JobEvent.job_id == job_id, JobEvent.id > after_id)
            .order_by(JobEvent.id.asc())
            .limit(limit)
        ).all()
        return [JobEventOut.model_validate(ev) for ev in rows]

    @staticmethod
    async def stream_job_events_sse(
        project_id: int,
        job_id: int,
        *,
        after_id: int = 0,
        poll_interval: float = 0.25,
        max_seconds: float = 60.0,
    ) -> AsyncIterator[str]:
        """实时 SSE 任务进度与事件流生成器。"""
        cursor = after_id
        elapsed = 0.0
        while elapsed < max_seconds:
            with SessionLocal() as db:
                job = db.scalar(select(Job).where(Job.id == job_id, Job.project_id == project_id))
                if job is None:
                    yield f"event: error\ndata: {json.dumps({'detail': '任务不存在'}, ensure_ascii=False)}\n\n"
                    return
                events = db.scalars(
                    select(JobEvent)
                    .where(JobEvent.job_id == job_id, JobEvent.id > cursor)
                    .order_by(JobEvent.id.asc())
                    .limit(100)
                ).all()
                for ev in events:
                    cursor = ev.id
                    payload = JobEventOut.model_validate(ev).model_dump(mode="json")
                    yield f"id: {ev.id}\nevent: {ev.event_type}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                if job.status in TERMINAL_JOB_STATUSES:
                    done_payload = {"job_id": job.id, "status": job.status, "progress": job.progress}
                    yield f"event: done\ndata: {json.dumps(done_payload, ensure_ascii=False)}\n\n"
                    return
            await asyncio.sleep(poll_interval)
            elapsed += poll_interval

    @staticmethod
    def recover_stale_jobs(db: Session, auth: AuthContext, project_id: int) -> dict[str, list[int]]:
        require_project_role(db, auth, project_id, min_role="owner")
        return execution_engine.recover_stale_jobs(db)

    @staticmethod
    def get_project_quota(db: Session, auth: AuthContext, project_id: int) -> ProjectQuotaOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        quota = execution_engine.get_or_default_quota(db, project_id)
        return ProjectQuotaOut.model_validate(quota)

    @staticmethod
    def upsert_project_quota(
        db: Session, auth: AuthContext, project_id: int, body: ProjectQuotaUpdate
    ) -> ProjectQuotaOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        quota = db.scalar(select(ProjectExecutionQuota).where(ProjectExecutionQuota.project_id == project_id))
        if quota is None:
            quota = ProjectExecutionQuota(project_id=project_id, **body.model_dump())
            db.add(quota)
        else:
            for k, v in body.model_dump().items():
                setattr(quota, k, v)
        db.flush()
        record_audit(
            db,
            action="execution_quota.update",
            resource_type="project_execution_quota",
            resource_id=project_id,
            summary=f"更新项目 #{project_id} 执行配额（并发={quota.max_concurrent_jobs}）",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(quota)
        return ProjectQuotaOut.model_validate(quota)

    # ─── 统一 TestRun / TestResult / Artifact 协议接口 ──────────────────────

    @staticmethod
    def create_run(
        db: Session,
        *,
        org_id: int,
        project_id: int,
        run_type: str,
        name: str,
        user_id: int | None,
        job_id: int | None = None,
        plan_id: int | None = None,
        suite_id: int | None = None,
        environment_id: int | None = None,
    ) -> TestRun:
        run = TestRun(
            organization_id=org_id,
            project_id=project_id,
            job_id=job_id,
            plan_id=plan_id,
            suite_id=suite_id,
            environment_id=environment_id,
            run_type=run_type,
            name=name,
            status="running",
            triggered_by=user_id,
            started_at=datetime.now(UTC),
        )
        db.add(run)
        db.flush()
        return run

    @staticmethod
    def add_result(
        db: Session,
        *,
        run: TestRun,
        case_title: str,
        status: str,
        duration_ms: int = 0,
        case_id: int | None = None,
        actual_result: str = "",
        error_message: str = "",
        step_logs: list | None = None,
        metrics_json: dict | None = None,
    ) -> TestResult:
        res = TestResult(
            run_id=run.id,
            project_id=run.project_id,
            case_id=case_id,
            case_title=case_title,
            status=status,
            duration_ms=duration_ms,
            actual_result=actual_result,
            error_message=error_message,
            step_logs=step_logs or [],
            metrics_json=metrics_json or {},
        )
        db.add(res)
        db.flush()
        return res

    @staticmethod
    def evaluate_run_status(
        *,
        total_count: int,
        passed_count: int,
        failed_count: int,
        blocked_count: int,
        skipped_count: int,
        cancelled_count: int,
        unexecuted_count: int,
    ) -> str:
        """统一测试运行结论判定（严禁将全量未执行、全量阻塞或空结果集判定为 passed）。"""
        if total_count <= 0:
            return "incomplete"
        if failed_count > 0:
            return "failed"
        if cancelled_count == total_count:
            return "cancelled"
        if blocked_count > 0:
            return "blocked"
        executed_count = passed_count + failed_count + blocked_count
        if executed_count <= 0 or passed_count <= 0:
            return "incomplete"
        return "passed"

    @staticmethod
    def finalize_run(
        db: Session,
        run: TestRun,
        *,
        summary_extra: dict[str, Any] | None = None,
        override_status: str | None = None,
        override_duration_ms: int | None = None,
    ) -> TestRun:
        rows = db.scalars(select(TestResult).where(TestResult.run_id == run.id)).all()
        run.total_count = len(rows)
        run.passed_count = sum(1 for r in rows if r.status == "passed")
        run.failed_count = sum(1 for r in rows if r.status in {"failed", "error"})
        run.blocked_count = sum(1 for r in rows if r.status == "blocked")
        run.skipped_count = sum(1 for r in rows if r.status == "skipped")
        run.cancelled_count = sum(1 for r in rows if r.status == "cancelled")
        run.unexecuted_count = sum(1 for r in rows if r.status in {"unexecuted", "pending", "not_run"})
        run.duration_ms = override_duration_ms if override_duration_ms is not None else sum(r.duration_ms for r in rows)
        run.status = override_status or ExecutionService.evaluate_run_status(
            total_count=run.total_count,
            passed_count=run.passed_count,
            failed_count=run.failed_count,
            blocked_count=run.blocked_count,
            skipped_count=run.skipped_count,
            cancelled_count=run.cancelled_count,
            unexecuted_count=run.unexecuted_count,
        )
        run.finished_at = datetime.now(UTC)
        executed_count = run.passed_count + run.failed_count + run.blocked_count
        pass_rate = round((run.passed_count / run.total_count) * 100, 2) if run.total_count else 0.0
        run.summary_json = {
            "status": run.status,
            "total_count": run.total_count,
            "executed_count": executed_count,
            "passed_count": run.passed_count,
            "failed_count": run.failed_count,
            "blocked_count": run.blocked_count,
            "skipped_count": run.skipped_count,
            "cancelled_count": run.cancelled_count,
            "unexecuted_count": run.unexecuted_count,
            "duration_ms": run.duration_ms,
            "pass_rate": pass_rate,
            **(summary_extra or {}),
        }
        db.flush()
        return run

    @staticmethod
    def save_artifact(
        db: Session,
        *,
        project_id: int,
        kind: str,
        filename: str,
        content: bytes,
        content_type: str = "application/octet-stream",
        run_id: int | None = None,
        result_id: int | None = None,
    ) -> Artifact:
        rel_path, size_bytes, digest = save_artifact_bytes(
            project_id=project_id, category=kind, filename=filename, content=content
        )
        art = Artifact(
            project_id=project_id,
            run_id=run_id,
            result_id=result_id,
            kind=kind,
            name=filename,
            content_type=content_type,
            storage_path=rel_path,
            size_bytes=size_bytes,
            sha256=digest,
        )
        db.add(art)
        db.flush()
        return art

    @staticmethod
    def register_existing_artifact(
        db: Session,
        *,
        project_id: int,
        kind: str,
        name: str,
        storage_path: str,
        size_bytes: int,
        sha256: str,
        content_type: str = "application/octet-stream",
        run_id: int | None = None,
        result_id: int | None = None,
    ) -> Artifact:
        """登记已落盘到受控产物目录的文件元数据（如真实 Allure 静态报告目录入口或增量日志文件）。"""
        resolve_artifact_path(storage_path)
        art = Artifact(
            project_id=project_id,
            run_id=run_id,
            result_id=result_id,
            kind=kind,
            name=name,
            content_type=content_type,
            storage_path=storage_path,
            size_bytes=size_bytes,
            sha256=sha256,
        )
        db.add(art)
        db.flush()
        return art

    @staticmethod
    def list_runs(
        db: Session, auth: AuthContext, project_id: int, *, page: int, page_size: int, run_type: str | None = None
    ) -> PaginatedResponse[TestRunOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(TestRun).where(TestRun.project_id == project_id)
        if run_type:
            stmt = stmt.where(TestRun.run_type == run_type)
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(stmt.order_by(TestRun.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
        return PaginatedResponse(items=[TestRunOut.model_validate(r) for r in rows], total=total, page=page, page_size=page_size)

    @staticmethod
    def get_run(db: Session, auth: AuthContext, project_id: int, run_id: int) -> TestRunOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        run = db.scalar(select(TestRun).where(TestRun.id == run_id, TestRun.project_id == project_id))
        if run is None:
            raise AppError(404, "RUN_NOT_FOUND", "执行记录不存在")
        return TestRunOut.model_validate(run)

    @staticmethod
    def list_results(db: Session, auth: AuthContext, project_id: int, run_id: int) -> list[TestResultOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        run = db.scalar(select(TestRun).where(TestRun.id == run_id, TestRun.project_id == project_id))
        if run is None:
            raise AppError(404, "RUN_NOT_FOUND", "执行记录不存在")
        rows = db.scalars(select(TestResult).where(TestResult.run_id == run_id).order_by(TestResult.id.asc())).all()
        return [TestResultOut.model_validate(r) for r in rows]

    @staticmethod
    def list_artifacts(db: Session, auth: AuthContext, project_id: int, run_id: int | None = None) -> list[ArtifactOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(Artifact).where(Artifact.project_id == project_id)
        if run_id is not None:
            stmt = stmt.where(Artifact.run_id == run_id)
        rows = db.scalars(stmt.order_by(Artifact.id.desc()).limit(200)).all()
        return [ArtifactOut.model_validate(a) for a in rows]

    @staticmethod
    def get_artifact_file(db: Session, auth: AuthContext, project_id: int, artifact_id: int):
        require_project_role(db, auth, project_id, min_role="viewer")
        art = db.scalar(select(Artifact).where(Artifact.id == artifact_id, Artifact.project_id == project_id))
        if art is None:
            raise AppError(404, "ARTIFACT_NOT_FOUND", "测试产物不存在")
        path = resolve_artifact_path(art.storage_path)
        if not path.exists():
            raise AppError(404, "ARTIFACT_FILE_MISSING", "产物文件不存在")
        return art, path
