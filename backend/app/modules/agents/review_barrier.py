"""评审门禁：需要复审的产物在接受前不能释放下游依赖。"""
from __future__ import annotations

import threading
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.modules.agents.event_store import emit_event
from app.modules.agents.reviewer_service import ReviewerService
from app.modules.agents.workspace_models import SuperAgentArtifact, SuperAgentTask, SuperAgentWorkerRun
from app.modules.execution.models import Job

_hold: threading.Event | None = None


def arm_review_hold() -> threading.Event:
    """测试用来卡住“已生成、尚未复审”的窗口。"""
    global _hold
    _hold = threading.Event()
    return _hold


def release_review_hold() -> None:
    global _hold
    event = _hold
    _hold = None
    if event is not None:
        event.set()


def has_unsettled_review(workers: list[SuperAgentWorkerRun]) -> bool:
    return any(worker.phase == "review_pending" for worker in workers)


def predecessor_ready(worker: SuperAgentWorkerRun, job: Job | None) -> bool:
    return worker.phase == "completed" and job is not None and job.status == "succeeded"


def apply_generation_gate(worker: SuperAgentWorkerRun, job: Job | None, artifact_id: int | None, finished: datetime) -> str:
    """有产物时先落非终态，分析节点可以直接完成。"""
    if artifact_id is None:
        worker.status, worker.phase, worker.finished_at = "succeeded", "completed", finished
        if job is not None:
            job.status, job.phase, job.progress, job.finished_at = "succeeded", "completed", 100, finished
        return "complete"
    worker.status, worker.phase, worker.finished_at = "waiting_approval", "review_pending", None
    if job is not None:
        job.status, job.phase, job.progress, job.finished_at = "waiting_approval", "generated", 80, None
    return "review"


def settle_worker_review(
    db: Session,
    task_id: int,
    worker_id: int,
    artifact_id: int,
    attempt_no: int,
    *,
    review_claim_id: str | None = None,
) -> dict[str, Any]:
    """复审接受后才原子发布完成并释放下游依赖；拒绝或返修仅重排队当前节点，过期试次不可覆盖。"""
    if _hold is not None:
        _hold.wait(timeout=8)
    task = db.get(SuperAgentTask, task_id)
    worker = db.get(SuperAgentWorkerRun, worker_id)
    if task is None or worker is None:
        return {"worker_run_id": worker_id, "status": "failed", "phase": "failed", "artifact_id": artifact_id}
    db.refresh(worker, with_for_update=True)
    if worker.phase != "review_pending" or worker.attempt_no != attempt_no:
        return {"worker_run_id": worker.id, "status": "stale", "phase": worker.phase, "artifact_id": artifact_id}
    if review_claim_id is not None and worker.review_claim_id != review_claim_id:
        return {"worker_run_id": worker.id, "status": "stale_claim", "phase": worker.phase, "artifact_id": artifact_id}
    if task.phase == "cancelled":
        worker.review_claim_id, worker.review_lease_expires_at = "", None
        db.commit()
        return {"worker_run_id": worker.id, "status": "cancelled", "phase": worker.phase, "artifact_id": artifact_id}
    artifact = db.get(SuperAgentArtifact, artifact_id)
    job = db.get(Job, worker.job_id) if worker.job_id else None
    if artifact is None:
        return _mark_review_failed(db, task, worker, job, artifact_id, "草稿不存在，不能视为通过")
    review = _review_once(db, task, artifact)
    db.refresh(worker)
    if worker.phase != "review_pending" or worker.attempt_no != attempt_no:
        return {"worker_run_id": worker.id, "status": "stale", "phase": worker.phase, "artifact_id": artifact_id}
    if review.get("should_rework"):
        return _queue_rework(db, task, worker, job, artifact_id, review)
    if review.get("decision") != "passed":
        return _mark_review_failed(db, task, worker, job, artifact_id, "复审未通过，任务没有被标成成功")
    return _publish_acceptance(db, task, worker, job, artifact_id)


def _review_once(db: Session, task: SuperAgentTask, artifact: SuperAgentArtifact) -> dict[str, Any]:
    if artifact.review_status != "pending":
        report = artifact.review_report_json or {}
        return {"decision": artifact.review_status, "should_rework": False, "report": report}
    return ReviewerService.review_artifact(db, task=task, artifact=artifact)


def _queue_rework(db: Session, task: SuperAgentTask, worker: SuperAgentWorkerRun, job: Job | None, artifact_id: int, review: dict[str, Any]) -> dict[str, Any]:
    task.rework_count += 1
    worker.attempt_no += 1
    worker.status, worker.phase = "queued", "queued"
    worker.review_claim_id, worker.review_lease_expires_at = "", None
    worker.finished_at = None
    worker.input_json = {**(worker.input_json or {}), "review_feedback": review.get("report") or {}}
    if job is not None:
        job.status, job.phase, job.finished_at, job.worker_id = "queued", "queued", None, ""
        job.attempt_no = worker.attempt_no
    emit_event(db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, worker_run_id=worker.id,
               job_id=worker.job_id, event_family="worker.retrying", payload={"worker_run_id": worker.id, "attempt_no": worker.attempt_no})
    db.commit()
    return {"worker_run_id": worker.id, "status": "rework", "phase": "queued", "artifact_id": artifact_id}


def _publish_acceptance(db: Session, task: SuperAgentTask, worker: SuperAgentWorkerRun, job: Job | None, artifact_id: int) -> dict[str, Any]:
    finished = datetime.now(UTC)
    worker.status, worker.phase, worker.finished_at = "succeeded", "completed", finished
    worker.review_claim_id, worker.review_lease_expires_at = "", None
    if job is not None:
        job.status, job.phase, job.progress, job.finished_at = "succeeded", "completed", 100, finished
    emit_event(
        db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, worker_run_id=worker.id, job_id=worker.job_id,
        event_family="worker.completed",
        payload={"worker_run_id": worker.id, "node_key": worker.node_key, "attempt_no": worker.attempt_no, "artifact_id": artifact_id, "review_gate": "accepted"},
    )
    db.commit()
    return {"worker_run_id": worker.id, "status": "succeeded", "phase": "completed", "artifact_id": artifact_id}


def _mark_review_failed(db: Session, task: SuperAgentTask, worker: SuperAgentWorkerRun, job: Job | None, artifact_id: int, reason: str) -> dict[str, Any]:
    finished = datetime.now(UTC)
    worker.status, worker.phase, worker.status_reason, worker.finished_at = "failed", "needs_human", reason, finished
    worker.review_claim_id, worker.review_lease_expires_at = "", None
    if job is not None:
        job.status, job.phase, job.finished_at, job.error_message = "failed", "needs_human", finished, reason
    emit_event(db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, worker_run_id=worker.id,
               job_id=worker.job_id, event_family="worker.failed", payload={"worker_run_id": worker.id, "status_reason": reason, "artifact_id": artifact_id})
    db.commit()
    return {"worker_run_id": worker.id, "status": "needs_human", "phase": "needs_human", "artifact_id": artifact_id}
