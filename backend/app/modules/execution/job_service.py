"""任务生命周期、事件流（REST/SSE）与项目执行配额服务。"""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import (
    TERMINAL_JOB_STATUSES,
    Job,
    JobEvent,
    ProjectExecutionQuota,
)
from app.modules.execution.schemas import (
    JobApprovalRequest,
    JobEventOut,
    JobOut,
    JobSubmitRequest,
    ProjectQuotaOut,
    ProjectQuotaUpdate,
)
from app.modules.system.service import record_audit


class JobService:
    """统一任务生命周期、审批、取消、SSE 事件流与配额管理服务。"""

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
        if idempotency_key:
            existing = db.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
            if existing is not None:
                return existing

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
        if normalized in {"failed", "timed_out"}:
            from app.modules.notifications.notification_service import NotificationService

            NotificationService.dispatch_event_safe(
                project_id=job.project_id,
                event_type="job_failed",
                title=f"执行任务失败：#{job.id}（{job.job_type}）",
                content=f"任务状态：{normalized}；失败原因：{error_message or '未提供错误详情'}",
                resource_type="job",
                resource_id=job.id,
            )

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
        return PaginatedResponse(
            items=[JobOut.model_validate(j) for j in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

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
        return execution_engine.recover_stale_jobs(db, project_id=project_id)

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
