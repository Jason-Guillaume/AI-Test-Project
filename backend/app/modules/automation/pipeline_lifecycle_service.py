"""流水线清单与生命周期：服务端筛选分页的清单与真实汇总、归档/恢复、复制为禁用草稿。

不改动调度器、Runner 与报告生成：归档通过关闭定时并递增 schedule_revision 让既有调度键失效，
调度主控与触发入口都只接受 published 状态；历史运行、版本与报告链接全部保留。
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.automation.models import GitRepository, Pipeline, PipelineRun, PipelineVersion
from app.modules.automation.pipeline_def_service import _to_pipeline_out
from app.modules.execution.engine import execution_engine
from app.modules.system.service import record_audit

ACTIVE_RUN_STATUSES = ("queued", "pending", "running", "waiting_approval")


def _load(db: Session, project_id: int, pipeline_id: int, *, lock: bool = False) -> Pipeline:
    stmt = select(Pipeline).where(Pipeline.id == pipeline_id, Pipeline.project_id == project_id)
    pipe = db.scalar(stmt.with_for_update() if lock else stmt)
    if pipe is None:
        raise AppError(404, "PIPELINE_NOT_FOUND", "流水线不存在")
    return pipe


def _audit(db: Session, auth: AuthContext, org_id: int, pipe: Pipeline, action: str, summary: str) -> None:
    record_audit(db, action=f"pipeline.{action}", resource_type="pipeline", resource_id=pipe.id, summary=summary,
                 actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=pipe.project_id)


def _latest_runs(db: Session, pipeline_ids: list[int]) -> dict[int, PipelineRun]:
    if not pipeline_ids:
        return {}
    rows = db.scalars(select(PipelineRun).where(PipelineRun.pipeline_id.in_(pipeline_ids))
                      .distinct(PipelineRun.pipeline_id).order_by(PipelineRun.pipeline_id, PipelineRun.id.desc())).all()
    return {r.pipeline_id: r for r in rows}


def _summary(db: Session, project_id: int) -> dict[str, int]:
    since = datetime.now(UTC) - timedelta(days=7)
    base = select(func.count()).select_from(Pipeline).where(Pipeline.project_id == project_id, Pipeline.status != "archived")
    return {
        "total": db.scalar(base) or 0,
        "scheduled_enabled": db.scalar(base.where(Pipeline.schedule_enabled.is_(True), Pipeline.status == "published")) or 0,
        "archived": db.scalar(select(func.count()).select_from(Pipeline).where(
            Pipeline.project_id == project_id, Pipeline.status == "archived")) or 0,
        "running": db.scalar(select(func.count(func.distinct(PipelineRun.pipeline_id))).where(
            PipelineRun.project_id == project_id, PipelineRun.status.in_(ACTIVE_RUN_STATUSES))) or 0,
        "recent_failures": db.scalar(select(func.count()).select_from(PipelineRun).where(
            PipelineRun.project_id == project_id, PipelineRun.status.in_(("failed", "timed_out")),
            PipelineRun.created_at >= since)) or 0,
    }


class PipelineLifecycleService:
    @staticmethod
    def inventory(
        db: Session, auth: AuthContext, project_id: int, *, keyword: str | None, status: str | None,
        scheduled: bool | None, include_archived: bool, page: int, page_size: int,
    ) -> dict[str, Any]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(Pipeline).where(Pipeline.project_id == project_id)
        if status:
            stmt = stmt.where(Pipeline.status == status)
        elif not include_archived:
            stmt = stmt.where(Pipeline.status != "archived")
        if scheduled is not None:
            stmt = stmt.where(Pipeline.schedule_enabled.is_(scheduled))
        if keyword:
            pattern = f"%{keyword.strip()}%"
            repo_ids = select(GitRepository.id).where(GitRepository.project_id == project_id, GitRepository.repo_url.ilike(pattern))
            stmt = stmt.where(or_(Pipeline.name.ilike(pattern), Pipeline.schedule_branch.ilike(pattern), Pipeline.repository_id.in_(repo_ids)))
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = list(db.scalars(stmt.order_by(Pipeline.id.desc()).offset((page - 1) * page_size).limit(page_size)).all())
        latest = _latest_runs(db, [p.id for p in rows])
        items = []
        for pipe in rows:
            run = latest.get(pipe.id)
            items.append({
                **_to_pipeline_out(pipe).model_dump(mode="json"),
                "archived_at": pipe.archived_at.isoformat() if pipe.archived_at else None,
                "latest_run": None if run is None else {
                    "id": run.id, "status": run.status, "branch": run.branch, "trigger_source": run.trigger_source,
                    "created_at": run.created_at.isoformat(), "finished_at": run.finished_at.isoformat() if run.finished_at else None,
                    "report_id": run.report_id,
                },
            })
        return {"items": items, "total": total, "page": page, "page_size": page_size, "summary": _summary(db, project_id)}

    @staticmethod
    def archive(db: Session, auth: AuthContext, project_id: int, pipeline_id: int, *, cancel_active: bool) -> dict[str, Any]:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        pipe = _load(db, project_id, pipeline_id, lock=True)
        if pipe.status == "archived":
            raise AppError(409, "PIPELINE_ALREADY_ARCHIVED", "流水线已归档")
        active = list(db.scalars(select(PipelineRun).where(
            PipelineRun.pipeline_id == pipe.id, PipelineRun.status.in_(ACTIVE_RUN_STATUSES))).all())
        pipe.schedule_enabled = False
        pipe.schedule_revision += 1  # 让已计算的调度触发键全部失效，避免与调度主控竞争
        pipe.status, pipe.archived_at = "archived", datetime.now(UTC)
        _audit(db, auth, org_id, pipe, "archive", f"归档流水线 {pipe.name}（活跃运行 {len(active)} 个，{'取消' if cancel_active else '允许完成'}）")
        db.commit()
        cancelled = []
        if cancel_active:
            for run in active:
                execution_engine.request_cancel_job(db, project_id=project_id, job_id=run.job_id, reason="流水线已归档")
                cancelled.append(run.id)
        return {"pipeline": _to_pipeline_out(pipe), "active_run_ids": [r.id for r in active], "cancelled_run_ids": cancelled}

    @staticmethod
    def restore(db: Session, auth: AuthContext, project_id: int, pipeline_id: int) -> Any:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        pipe = _load(db, project_id, pipeline_id, lock=True)
        if pipe.status != "archived":
            raise AppError(409, "PIPELINE_NOT_ARCHIVED", "流水线未归档")
        # 恢复后定时保持关闭，需重新校验后再启用
        pipe.status = "published" if pipe.published_version else "draft"
        pipe.archived_at, pipe.schedule_enabled = None, False
        _audit(db, auth, org_id, pipe, "restore", f"恢复流水线 {pipe.name}（定时保持关闭）")
        db.commit()
        return _to_pipeline_out(pipe)

    @staticmethod
    def duplicate(db: Session, auth: AuthContext, project_id: int, pipeline_id: int) -> Any:
        """复制为未发布草稿：不复制 Webhook 密钥地址，不启用定时，凭据仅以同项目已授权引用保留。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        src = _load(db, project_id, pipeline_id)
        skip = {"id", "name", "status", "current_version", "published_version", "schedule_enabled", "schedule_revision",
                "schedule_last_triggered_at", "schedule_last_skip_reason", "notify_webhook_url", "archived_at",
                "created_by", "created_at", "updated_at"}
        data = {c.key: getattr(src, c.key) for c in Pipeline.__table__.columns if c.key not in skip}
        copy = Pipeline(**data, name=f"{src.name} 副本"[:200], status="draft", current_version=1, published_version=None,
                        schedule_enabled=False, schedule_revision=1, notify_webhook_url="", created_by=auth.user_id)
        db.add(copy)
        db.flush()
        db.add(PipelineVersion(pipeline_id=copy.id, version_number=1, status="draft", definition_format=copy.definition_format,
                               definition_yaml=copy.definition_yaml, definition_json=copy.definition_json,
                               change_note=f"复制自流水线 #{src.id}", created_by=auth.user_id))
        _audit(db, auth, org_id, copy, "duplicate", f"复制流水线 #{src.id} 为禁用草稿 #{copy.id}")
        db.commit()
        return _to_pipeline_out(copy)
