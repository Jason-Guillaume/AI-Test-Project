"""单层动态 Worker 执行运行时（线程安全、检查点暂停、缺规则挂起、容错降级与草稿落库）。

严格不变量：
- 每个 Worker 线程独享数据库 SessionLocal()，支持 ThreadPoolExecutor 真实并发与重叠时间戳；
- 单层约束：绝不派生子 Worker 或修改计划；
- 检查点诚实暂停（先检查 job.pause_requested，再转入 phase='paused' 并发 worker.paused）；
- 缺失关键业务规则时仅挂起当前 Worker 及下游，绝不阻塞无关并行兄弟分支。
"""
from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.deps import AuthContext, resolve_project_context
from app.core.redaction import redact_sensitive_text
from app.modules.agents.artifact_service import ArtifactService
from app.modules.agents.event_store import emit_event
from app.modules.agents.generated_artifact import ARTIFACT_OUTPUTS
from app.modules.agents.plan_validator import ROLE_TEMPLATES
from app.modules.agents.review_barrier import apply_generation_gate, settle_worker_review
from app.modules.agents.worker_helpers import run_workspace_worker
from app.modules.agents.workspace_models import (
    SuperAgentArtifact,
    SuperAgentHumanRequest,
    SuperAgentTask,
    SuperAgentWorkerRun,
)
from app.modules.execution.models import Job


def _check_control_signal(db: Session, task: SuperAgentTask, worker: SuperAgentWorkerRun, job: Job | None) -> str | None:
    """检查取消或暂停信号；返回 'cancelled' / 'paused' 或 None。"""
    db.expire_all()
    refreshed_task = db.get(SuperAgentTask, task.id)
    parent_job = db.get(Job, refreshed_task.parent_job_id) if (refreshed_task and refreshed_task.parent_job_id) else None
    child_job = db.get(Job, job.id) if job is not None else None
    if (parent_job and parent_job.cancel_requested) or (child_job and child_job.cancel_requested):
        return "cancelled"
    if (parent_job and parent_job.pause_requested) or (child_job and child_job.pause_requested):
        return "paused"
    return None


def _apply_checkpoint_stop(
    db: Session, task: SuperAgentTask, worker: SuperAgentWorkerRun, job: Job | None, signal: str
) -> dict[str, Any]:
    now = datetime.now(UTC)
    if signal == "cancelled":
        worker.status, worker.phase, worker.status_reason, worker.finished_at = "cancelled", "cancelled", "用户取消任务或单 Worker", now
        if job is not None:
            job.status, job.phase, job.finished_at = "cancelled", "cancelled", now
        ev_name = "worker.cancelled"
    else:
        worker.status, worker.phase, worker.status_reason = "waiting_approval", "paused", "已在安全检查点停驻，等待恢复"
        if job is not None:
            job.status, job.phase, job.status_reason = "waiting_approval", "paused", worker.status_reason
        ev_name = "worker.paused"
    emit_event(
        db, project_id=task.project_id, task_id=task.id, session_id=task.session_id,
        worker_run_id=worker.id, job_id=worker.job_id, event_family=ev_name,
        payload={"worker_run_id": worker.id, "node_key": worker.node_key, "phase": worker.phase, "status_reason": worker.status_reason},
    )
    db.commit()
    return {"worker_run_id": worker.id, "status": worker.status, "phase": worker.phase}


def _needs_missing_business_rule(task: SuperAgentTask, worker: SuperAgentWorkerRun) -> bool:
    inputs = dict(worker.input_json or {})
    if inputs.get("human_input_resolved"):
        return False
    if inputs.get("require_human_input") or inputs.get("require_missing_rule"):
        return True
    if "require_missing_rule" in (task.goal or "") and worker.role_template in {"requirement_analyst", "api_analyst", "case_designer"}:
        return True
    return False


def _suspend_for_missing_input(
    db: Session, task: SuperAgentTask, worker: SuperAgentWorkerRun, job: Job | None, *, question: str | None = None,
) -> dict[str, Any]:
    """持久化 missing_input 人工介入请求并仅挂起当前 Worker，不阻塞无关兄弟分支。"""
    all_workers = list(
        db.scalars(
            select(SuperAgentWorkerRun).where(
                SuperAgentWorkerRun.task_id == task.id,
                SuperAgentWorkerRun.plan_version == task.current_plan_version,
            )
        ).all()
    )
    blocked = {worker.node_key}
    changed = True
    while changed:
        changed = False
        for w in all_workers:
            if w.node_key not in blocked and any(d in blocked for d in (w.depends_on_keys or [])):
                blocked.add(w.node_key)
                changed = True
    continuing = sorted(w.node_key for w in all_workers if w.node_key not in blocked)

    question = question or str((worker.input_json or {}).get("missing_rule_prompt") or "请补充关键业务规则（例如：重复提交幂等窗口时长或异常码约定），提交后将自动继续当前分支。")
    req = SuperAgentHumanRequest(
        project_id=task.project_id,
        task_id=task.id,
        worker_run_id=worker.id,
        request_type="missing_input",
        title=f"需要补充业务规则：{worker.title}",
        prompt=question,
        schema_json={"type": "object", "properties": {"rule_answer": {"type": "string", "title": "业务规则说明"}}, "required": ["rule_answer"]},
        payload_json={
            "worker_run_id": worker.id,
            "node_key": worker.node_key,
            "blocked_nodes": sorted(blocked),
            "continuing_nodes": continuing,
        },
        bound_revision=task.current_plan_version,
        impact_summary=f"仅阻塞节点 {', '.join(sorted(blocked))}；其余分支 {', '.join(continuing) or '无'} 继续执行",
        risk_level="low",
        status="pending",
        requested_by_worker=worker.node_key,
    )
    db.add(req)
    db.flush()
    worker.status = "waiting_approval"
    worker.phase = "waiting_input"
    worker.status_reason = "等待人工补充关键业务规则"
    if job is not None:
        job.status = "waiting_approval"
        job.phase = "waiting_input"
        job.status_reason = worker.status_reason
    emit_event(
        db, project_id=task.project_id, task_id=task.id, session_id=task.session_id,
        worker_run_id=worker.id, job_id=worker.job_id,
        event_family="human.input.required",
        payload={
            "request_id": req.id,
            "request_type": "missing_input",
            "worker_run_id": worker.id,
            "node_key": worker.node_key,
            "title": req.title,
            "blocked_nodes": sorted(blocked),
            "continuing_nodes": continuing,
        },
    )
    db.commit()
    return {"worker_run_id": worker.id, "status": "waiting_approval", "phase": "waiting_input", "request_id": req.id}


def _load_upstream_outputs(db: Session, task: SuperAgentTask, worker: SuperAgentWorkerRun) -> dict[str, Any]:
    dep_keys = list(worker.depends_on_keys or [])
    if not dep_keys:
        return {}
    rows = db.scalars(
        select(SuperAgentWorkerRun).where(
            SuperAgentWorkerRun.task_id == task.id,
            SuperAgentWorkerRun.plan_version == task.current_plan_version,
            SuperAgentWorkerRun.node_key.in_(dep_keys),
        )
    ).all()
    return {w.node_key: (w.output_json or {}) for w in rows}


def _persist_worker_artifact(
    db: Session,
    *,
    task: SuperAgentTask,
    worker: SuperAgentWorkerRun,
    artifact_type: str,
    content_json: dict[str, Any],
    source_refs: list[dict[str, Any]],
) -> int:
    existing = db.scalar(
        select(SuperAgentArtifact).where(
            SuperAgentArtifact.task_id == task.id,
            SuperAgentArtifact.worker_run_id == worker.id,
            SuperAgentArtifact.artifact_type == artifact_type,
        )
    )
    if existing is not None:
        ArtifactService.add_ai_suggestion(
            db,
            project_id=task.project_id,
            artifact_id=existing.id,
            base_revision=existing.current_revision,
            content_json=content_json,
            author_type="worker",
            author_label=worker.node_key,
        )
        return existing.id

    idem_key = f"sa_art:{task.id}:{worker.node_key}:v{task.current_plan_version}:{artifact_type}"
    art = ArtifactService.create_artifact_draft(
        db,
        project_id=task.project_id,
        task_id=task.id,
        worker_run_id=worker.id,
        artifact_type=artifact_type,
        title=f"{worker.title} - {artifact_type} 草稿",
        content_json=content_json,
        source_refs=source_refs,
        author_type="worker",
        author_label=worker.node_key,
        idempotency_key=idem_key,
    )
    return art.id


def _finalize_worker_success(
    db: Session,
    *,
    task: SuperAgentTask,
    worker: SuperAgentWorkerRun,
    job: Job | None,
    model_res: dict[str, Any],
    ctx_data: dict[str, Any],
    artifact_id: int | None,
    artifact_type: str,
) -> dict[str, Any]:
    finished = datetime.now(UTC)
    worker.model_config_id = model_res["model_config_id"]
    worker.actual_model_name = model_res["actual_model_name"]
    worker.actual_provider = model_res["actual_provider"]
    worker.usage_json = model_res["usage"]
    worker.output_json = {
        "summary": model_res["text"],
        "structured_output": model_res.get("structured_output"),
        "artifact_id": artifact_id,
        "artifact_type": artifact_type or None,
        "fallback_used": model_res["fallback_used"],
        "retry_history": model_res["retry_history"],
        "source_refs": ctx_data["source_refs"][:10],
        "citations": [r for r in ctx_data["source_refs"] if r.get("ref_type") == "knowledge_chunk"][:10],
        "rag_hit_count": len(ctx_data["rag_hits"]),
    }
    if job is not None:
        job.usage_json = model_res["usage"]
        job.result_summary = {"worker_run_id": worker.id, "artifact_id": artifact_id, "actual_model_name": worker.actual_model_name}
    gate = apply_generation_gate(worker, job, artifact_id, finished)
    attempt_no = worker.attempt_no
    emit_event(
        db, project_id=task.project_id, task_id=task.id, session_id=task.session_id,
        worker_run_id=worker.id, job_id=worker.job_id,
        event_family="usage.updated", payload=model_res["usage"],
    )
    if gate == "complete":
        emit_event(
            db, project_id=task.project_id, task_id=task.id, session_id=task.session_id,
            worker_run_id=worker.id, job_id=worker.job_id, event_family="worker.completed",
            payload={"worker_run_id": worker.id, "node_key": worker.node_key, "attempt_no": attempt_no, "artifact_id": artifact_id},
        )
    else:
        emit_event(
            db, project_id=task.project_id, task_id=task.id, session_id=task.session_id,
            worker_run_id=worker.id, job_id=worker.job_id, event_family="worker.progress",
            payload={"worker_run_id": worker.id, "node_key": worker.node_key, "phase": "review_pending", "artifact_id": artifact_id},
        )
    db.commit()
    if gate == "review":
        return settle_worker_review(db, task.id, worker.id, artifact_id or 0, attempt_no)
    return {"worker_run_id": worker.id, "status": "succeeded", "phase": "completed", "artifact_id": artifact_id}


def _mark_worker_running(db: Session, task: SuperAgentTask, worker: SuperAgentWorkerRun, job: Job | None) -> None:
    now = datetime.now(UTC)
    worker.started_at = now
    worker.status = "running"
    worker.phase = "running"
    worker.status_reason = ""
    if job is not None:
        job.status = "running"
        job.phase = "running"
        job.started_at = job.started_at or now
        job.heartbeat_at = now
    emit_event(
        db, project_id=task.project_id, task_id=task.id, session_id=task.session_id,
        worker_run_id=worker.id, job_id=worker.job_id,
        event_family="worker.started",
        payload={"worker_run_id": worker.id, "node_key": worker.node_key, "role_template": worker.role_template, "attempt_no": worker.attempt_no, "started_at": now.isoformat()},
    )
    db.commit()


def _assert_claim_still_owned(db: Session, job: Job | None, claim_id: str | None) -> bool:
    if not claim_id or job is None:
        return True
    db.refresh(job)
    if job.worker_id != claim_id:
        return False
    now = datetime.now(UTC)
    job.heartbeat_at = now
    job.lease_expires_at = now + timedelta(seconds=max(job.timeout_seconds, 60) + 120)
    return True


def _execute_worker_in_session(db: Session, worker_run_id: int, auth: AuthContext, claim_id: str | None = None) -> dict[str, Any]:
    worker = db.get(SuperAgentWorkerRun, worker_run_id)
    if worker is None:
        return {"worker_run_id": worker_run_id, "status": "failed", "error": "Worker 记录不存在"}
    task = db.get(SuperAgentTask, worker.task_id)
    if task is None:
        return {"worker_run_id": worker_run_id, "status": "failed", "error": "父任务不存在"}
    job = db.get(Job, worker.job_id) if worker.job_id else None
    if not _assert_claim_still_owned(db, job, claim_id):
        return {"worker_run_id": worker_run_id, "status": "stale_claim", "phase": worker.phase}

    sig = _check_control_signal(db, task, worker, job)
    if sig:
        return _apply_checkpoint_stop(db, task, worker, job, sig)
    resolve_project_context(db, auth, task.project_id, min_role="tester")
    _mark_worker_running(db, task, worker, job)

    if _needs_missing_business_rule(task, worker):
        return _suspend_for_missing_input(db, task, worker, job)

    inputs = dict(worker.input_json or {})
    delay_ms = min(max(int(inputs.get("work_delay_ms") or 0), 0), 2000) if settings.ENVIRONMENT == "test" else 0
    if delay_ms > 0:
        time.sleep(delay_ms / 1000.0)

    sig = _check_control_signal(db, task, worker, job)
    if sig:
        return _apply_checkpoint_stop(db, task, worker, job, sig)
    if not _assert_claim_still_owned(db, job, claim_id):
        return {"worker_run_id": worker_run_id, "status": "stale_claim", "phase": worker.phase}

    tpl = ROLE_TEMPLATES.get(worker.role_template)
    artifact_type = str(inputs.get("produces_artifact_type") or (tpl.default_artifact_type if tpl else "") or "").strip()
    if artifact_type and artifact_type not in ARTIFACT_OUTPUTS:
        raise ValueError("节点指定了不受支持的产物类型")
    model_res, ctx_data = run_workspace_worker(db, auth, task, worker, _load_upstream_outputs(db, task, worker), artifact_type)
    if model_res.get("suspended"):
        return model_res

    sig = _check_control_signal(db, task, worker, job)
    if sig:
        return _apply_checkpoint_stop(db, task, worker, job, sig)
    if not _assert_claim_still_owned(db, job, claim_id):
        return {"worker_run_id": worker_run_id, "status": "stale_claim", "phase": worker.phase}

    content = model_res.get("structured_output") or {}
    if content.get("missing_input"):
        worker.usage_json = model_res["usage"]
        return _suspend_for_missing_input(db, task, worker, job, question=content["missing_input"])

    artifact_id: int | None = None
    if artifact_type and not inputs.get("skip_artifact"):
        artifact_id = _persist_worker_artifact(
            db, task=task, worker=worker, artifact_type=artifact_type,
            content_json=content, source_refs=ctx_data["source_refs"],
        )
    return _finalize_worker_success(
        db, task=task, worker=worker, job=job, model_res=model_res,
        ctx_data=ctx_data, artifact_id=artifact_id, artifact_type=artifact_type,
    )


class WorkerExecutor:
    """单层动态 Worker 线程安全执行器。"""

    @staticmethod
    def execute_worker(worker_run_id: int, auth: AuthContext, *, claim_id: str | None = None) -> dict[str, Any]:
        """在独立数据库会话中执行单个 Worker，任何真实异常均落库失败态并发出 worker.failed。"""
        with SessionLocal() as db:
            try:
                return _execute_worker_in_session(db, worker_run_id, auth, claim_id=claim_id)
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                worker = db.get(SuperAgentWorkerRun, worker_run_id)
                if worker is not None:
                    job = db.get(Job, worker.job_id) if worker.job_id else None
                    if claim_id and job is not None and job.worker_id != claim_id:
                        return {"worker_run_id": worker_run_id, "status": "stale_claim", "phase": worker.phase}
                    now = datetime.now(UTC)
                    worker.status = "failed"
                    worker.phase = "failed"
                    worker.status_reason = redact_sensitive_text(str(exc))[:1000]
                    worker.finished_at = now
                    if job is not None:
                        job.status = "failed"
                        job.phase = "failed"
                        job.error_message = worker.status_reason
                        job.finished_at = now
                    emit_event(
                        db, project_id=worker.project_id, task_id=worker.task_id,
                        worker_run_id=worker.id, job_id=worker.job_id,
                        event_family="worker.failed",
                        payload={"worker_run_id": worker.id, "node_key": worker.node_key, "attempt_no": worker.attempt_no, "status_reason": worker.status_reason},
                    )
                    db.commit()
                return {"worker_run_id": worker_run_id, "status": "failed", "phase": "failed", "error": redact_sensitive_text(str(exc))}
