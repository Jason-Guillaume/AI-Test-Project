"""摘要后台任务预览、幂等指纹校验、串行修订分配与状态门面（K04/K05/K07）。"""
from __future__ import annotations

import hashlib
import uuid
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import TERMINAL_JOB_STATUSES, Job
from app.modules.knowledge.models import KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSummary
from app.modules.knowledge.summaries.budget import SummaryBudgetPolicy, plan_budget
from app.modules.knowledge.summaries.manifest import (
    DEFAULT_MAX_BATCH_DOCUMENTS,
    HARD_MAX_BATCH_DOCUMENTS,
    build_manifest_for_units,
    canonical_hash,
    resolve_scope_units,
)
from app.modules.knowledge.summaries.model_binding import resolve_effective_summary_model
from app.modules.knowledge.summaries.schemas import (
    SummaryJobCreateRequest,
    SummaryJobOut,
    SummaryJobPreviewOut,
    SummaryJobPreviewRequest,
)
from app.modules.knowledge.summaries.templates import PROMPT_VERSION
from app.modules.knowledge.summaries.worker import (
    acquire_scope_advisory_lock,
    handle_knowledge_summary_job,
    register_summary_job_handler,
    set_summary_llm_adapter,
)

__all__ = [
    "DEFAULT_MAX_BATCH_DOCUMENTS",
    "HARD_MAX_BATCH_DOCUMENTS",
    "acquire_scope_advisory_lock",
    "allocate_next_revision",
    "cancel_summary_job",
    "enqueue_summary_job",
    "get_summary_job",
    "handle_knowledge_summary_job",
    "preview_summary_job",
    "register_summary_job_handler",
    "retry_summary_job",
    "set_summary_llm_adapter",
]


def _acquire_idempotency_lock(db: Session, idem_key: str) -> None:
    """对幂等键施加事务咨询锁，防止并发相同 idempotency_key 触发唯一约束竞争。"""
    digest = hashlib.sha256(f"ksum_idem:{idem_key}".encode()).digest()[:8]
    lock_id = int.from_bytes(digest, byteorder="big", signed=True)
    db.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": lock_id})


def allocate_next_revision(db: Session, project_id: int, scope_type: str, scope_key: str) -> int:
    """在作用域事务咨询锁保护下串行分配下一连续修订号，杜绝并发修订号碰撞。"""
    acquire_scope_advisory_lock(db, project_id, scope_type, scope_key)
    current_max = db.scalar(
        select(func.max(KnowledgeSummary.revision_number)).where(
            KnowledgeSummary.project_id == project_id,
            KnowledgeSummary.scope_type == scope_type,
            KnowledgeSummary.scope_key == scope_key,
        )
    )
    return int(current_max or 0) + 1


def _build_request_fingerprint(
    project_id: int,
    scope_type: str,
    scope_key: str,
    model_config_id: int | None,
    force_regenerate: bool,
) -> str:
    """计算幂等键绑定的请求指纹，防止同一 idempotency_key 被误用于不同范围或模型。"""
    return canonical_hash(
        {
            "project_id": int(project_id),
            "scope_type": scope_type,
            "scope_key": scope_key,
            "model_config_id": model_config_id,
            "force_regenerate": bool(force_regenerate),
        }
    )


def _extract_existing_fingerprint(job: Job) -> str:
    payload = job.payload or {}
    stored = payload.get("request_fingerprint")
    if isinstance(stored, str) and stored:
        return stored
    raw_req = payload.get("request") or {}
    return _build_request_fingerprint(
        job.project_id,
        str(payload.get("scope_type") or ""),
        str(payload.get("scope_key") or ""),
        payload.get("model_config_id"),
        bool(raw_req.get("force_regenerate", False)),
    )


def preview_summary_job(
    db: Session,
    auth: AuthContext,
    project_id: int,
    req: SummaryJobPreviewRequest,
) -> SummaryJobPreviewOut:
    """零模型调用预览摘要范围、全量分母与分批剩余量、预算计划与模型可用性。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    scope_key, kb, docs, sections_by_doc, truncated = resolve_scope_units(db, project_id, req)
    _, manifest_digest = build_manifest_for_units(req.scope_type, scope_key, docs, sections_by_doc)
    binding = resolve_effective_summary_model(db, org_id, kb=kb, override_model_id=req.model_config_id)

    total_sections = sum(len(v) for v in sections_by_doc.values())
    total_chars = sum(len(s.normalized_text or "") for secs in sections_by_doc.values() for s in secs)
    if total_chars == 0:
        total_chars = sum(len(d.content or "") for d in docs)
    est_tokens = max(1, total_chars // 2)

    batch_size = min(req.max_batch_documents, HARD_MAX_BATCH_DOCUMENTS)
    selected_count = len(docs)
    remaining_count = max(0, int(truncated))
    total_authorized = selected_count + remaining_count
    is_explicit = req.scope_type == "section" or (
        req.scope_type == "document" and (req.document_id is not None or bool(req.document_ids))
    )
    scope_mode = "explicit_subset" if is_explicit else "full_scope"

    policy = SummaryBudgetPolicy.from_kb_config(kb.summary_config_json if kb is not None else None)
    budget_plan = plan_budget(
        policy,
        source_chars=total_chars,
        partition_count=max(1, total_sections if total_sections > 0 else selected_count),
        reduction_calls=1 if (req.scope_type in ("topic", "base") or total_sections > 1) else 0,
    )

    warnings: list[str] = []
    if remaining_count > 0:
        warnings.append(
            f"匹配文档超出单批上限（{batch_size} 篇），本批已选 {selected_count} 篇，剩余 {remaining_count} 篇可续批。"
        )
    if total_sections == 0:
        warnings.append("目标文档尚未生成活跃阅读章节投影，执行前需先完成解析与投影构建。")
    if not binding.available:
        warnings.append(binding.unavailable_reason or "未配置可用对话模型，将回退确定性原文抽取兜底。")
    if not budget_plan.get("within_policy", True):
        warnings.extend(budget_plan.get("violations") or [])

    return SummaryJobPreviewOut(
        scope_type=req.scope_type, scope_key=scope_key, document_count=selected_count,
        section_count=total_sections, estimated_input_tokens=est_tokens, max_batch_documents=batch_size,
        truncated_document_count=remaining_count, manifest_digest=manifest_digest,
        model_available=binding.available, model_name=binding.model_name, model_fingerprint=binding.fingerprint,
        will_use_extractive_fallback=not binding.available, warnings=warnings,
        total_authorized=total_authorized, selected_count=selected_count, remaining_count=remaining_count,
        batch_size=batch_size, scope_mode=scope_mode, continuation_available=remaining_count > 0,
        budget_plan=budget_plan,
    )


def _job_to_out(db: Session, job: Job, *, deduplicated: bool = False) -> SummaryJobOut:
    rows = list(db.scalars(select(KnowledgeSummary).where(KnowledgeSummary.job_id == job.id)).all())
    return SummaryJobOut(
        job_id=job.id, project_id=job.project_id, status=job.status, phase=job.phase, progress=job.progress,
        deduplicated=deduplicated, summary_ids=[r.id for r in rows],
        coverage_processed=sum(int(r.coverage_processed or 0) for r in rows),
        coverage_total=sum(int(r.coverage_total or 0) for r in rows),
        error_message=job.error_message, usage=dict(job.usage_json or {}),
        result_summary=dict(job.result_summary or {}),
        created_at=job.created_at, started_at=job.started_at, finished_at=job.finished_at,
    )


def _build_idempotency_key(project_id: int, req: SummaryJobCreateRequest, manifest_digest: str, model_fp: str) -> str:
    if req.idempotency_key:
        return req.idempotency_key[:120]
    model_tag = model_fp or "extractive"
    if req.force_regenerate:
        return f"ksum:{project_id}:{req.scope_type}:{manifest_digest[:12]}:{uuid.uuid4().hex[:8]}"[:120]
    return f"ksum:{project_id}:{req.scope_type}:{manifest_digest[:16]}:{model_tag[:16]}"[:120]


def _persist_queued_revisions(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    job_id: int,
    req: SummaryJobCreateRequest,
    scope_key: str,
    kb_id: int | None,
    docs: list[KnowledgeDocument],
    sections_by_doc: dict[int, list[Any]],
    manifest: dict[str, Any],
    manifest_digest: str,
    model_config_id: int | None,
    model_fingerprint: str,
    idem_key: str,
) -> None:
    targets: list[tuple[str, KnowledgeDocument | None, int | None, dict[str, Any], str]] = []
    if req.scope_type == "document" and len(docs) > 1:
        for doc in docs:
            d_key = f"doc:{doc.id}:v{doc.current_version}"
            d_manifest, d_hash = build_manifest_for_units("document", d_key, [doc], {doc.id: sections_by_doc[doc.id]})
            targets.append((d_key, doc, None, d_manifest, d_hash))
    else:
        doc_ref = docs[0] if req.scope_type in ("section", "document") else None
        sec_ref = req.section_id if req.scope_type == "section" else None
        targets.append((scope_key, doc_ref, sec_ref, manifest, manifest_digest))

    # 按 scope_key 确定性排序后再逐一加锁，避免并发批量入队产生锁序死锁
    for t_key, doc_ref, sec_ref, t_manifest, t_hash in sorted(targets, key=lambda item: item[0]):
        rev_no = allocate_next_revision(db, project_id, req.scope_type, t_key)
        proj_rev = (
            sections_by_doc[doc_ref.id][0].projection_revision
            if doc_ref is not None and sections_by_doc.get(doc_ref.id)
            else ""
        )
        db.add(
            KnowledgeSummary(
                project_id=project_id,
                knowledge_base_id=kb_id if kb_id is not None else (doc_ref.knowledge_base_id if doc_ref else None),
                scope_type=req.scope_type, scope_key=t_key,
                document_id=doc_ref.id if doc_ref is not None else None,
                document_version=doc_ref.current_version if doc_ref is not None else None,
                section_id=sec_ref, projection_revision=proj_rev, revision_number=rev_no, is_current=False,
                input_manifest_hash=t_hash, source_manifest_json=t_manifest, prompt_version=PROMPT_VERSION,
                output_schema_version=1, model_config_id=model_config_id, model_fingerprint=model_fingerprint,
                idempotency_fingerprint=idem_key, generation_status="queued", review_status="not_reviewed",
                job_id=job_id, created_by=user_id,
            )
        )


def enqueue_summary_job(
    db: Session,
    auth: AuthContext,
    project_id: int,
    req: SummaryJobCreateRequest,
    *,
    auto_dispatch: bool = True,
) -> SummaryJobOut:
    """幂等提交摘要生成任务，强绑定请求指纹并在事务内串行分配修订号。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    scope_key, kb, docs, sections_by_doc, _ = resolve_scope_units(db, project_id, req)
    manifest, manifest_digest = build_manifest_for_units(req.scope_type, scope_key, docs, sections_by_doc)
    binding = resolve_effective_summary_model(db, org_id, kb=kb, override_model_id=req.model_config_id)
    idem_key = _build_idempotency_key(project_id, req, manifest_digest, binding.fingerprint)
    request_fingerprint = _build_request_fingerprint(
        project_id, req.scope_type, scope_key, binding.model_config_id, req.force_regenerate
    )

    _acquire_idempotency_lock(db, idem_key)
    job_payload = {
        "request": req.model_dump(mode="json"),
        "request_fingerprint": request_fingerprint,
        "organization_id": org_id,
        "scope_type": req.scope_type,
        "scope_key": scope_key,
        "manifest_digest": manifest_digest,
        "allow_extractive_fallback": req.allow_extractive_fallback,
        "model_config_id": binding.model_config_id,
        "knowledge_base_id": kb.id if kb is not None else req.knowledge_base_id,
    }
    job, deduplicated = execution_engine.submit_job(
        db, org_id=org_id, project_id=project_id, job_type="knowledge_summary", user_id=auth.user_id,
        payload=job_payload, concurrency_key=f"ksum:{project_id}", idempotency_key=idem_key,
        is_idempotent=True, auto_dispatch=False, commit=False,
    )
    if deduplicated:
        if job.project_id != project_id or _extract_existing_fingerprint(job) != request_fingerprint:
            db.rollback()
            raise AppError(
                409, "IDEMPOTENCY_CONFLICT", "幂等键已被其他范围、模型或参数的摘要任务占用，请更换 idempotency_key"
            )
        db.commit()
        return _job_to_out(db, job, deduplicated=True)

    _persist_queued_revisions(
        db, project_id=project_id, user_id=auth.user_id, job_id=job.id, req=req, scope_key=scope_key,
        kb_id=kb.id if kb is not None else None, docs=docs, sections_by_doc=sections_by_doc,
        manifest=manifest, manifest_digest=manifest_digest, model_config_id=binding.model_config_id,
        model_fingerprint=binding.fingerprint, idem_key=idem_key,
    )
    db.commit()
    if auto_dispatch and job.status == "queued":
        execution_engine.dispatch_pending_jobs()
    db.refresh(job)
    return _job_to_out(db, job, deduplicated=False)


def get_summary_job(db: Session, auth: AuthContext, project_id: int, job_id: int) -> SummaryJobOut:
    """查询摘要任务执行进度、覆盖度与脱敏用量。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    job = db.scalar(
        select(Job).where(Job.id == job_id, Job.project_id == project_id, Job.job_type == "knowledge_summary")
    )
    if job is None:
        raise AppError(404, "SUMMARY_JOB_NOT_FOUND", f"摘要任务 #{job_id} 不存在")
    return _job_to_out(db, job)


def cancel_summary_job(
    db: Session, auth: AuthContext, project_id: int, job_id: int, *, reason: str = "用户主动取消摘要任务"
) -> SummaryJobOut:
    """取消排队中或运行中的摘要任务，并将未发布修订同步标记为 cancelled。"""
    require_project_role(db, auth, project_id, min_role="tester")
    job = db.scalar(
        select(Job).where(Job.id == job_id, Job.project_id == project_id, Job.job_type == "knowledge_summary")
    )
    if job is None:
        raise AppError(404, "SUMMARY_JOB_NOT_FOUND", f"摘要任务 #{job_id} 不存在")
    job = execution_engine.request_cancel_job(db, project_id=project_id, job_id=job_id, reason=reason)
    db.execute(
        update(KnowledgeSummary)
        .where(
            KnowledgeSummary.job_id == job_id,
            KnowledgeSummary.project_id == project_id,
            KnowledgeSummary.generation_status.in_(("queued", "running")),
        )
        .values(generation_status="cancelled", is_current=False, failure_category="cancelled", failure_message=reason)
    )
    db.commit()
    return _job_to_out(db, job)


def retry_summary_job(
    db: Session, auth: AuthContext, project_id: int, job_id: int, *, auto_dispatch: bool = True
) -> SummaryJobOut:
    """对已终态（failed/cancelled/timed_out）的摘要任务创建新修订并重新入队。"""
    require_project_role(db, auth, project_id, min_role="tester")
    job = db.scalar(
        select(Job).where(Job.id == job_id, Job.project_id == project_id, Job.job_type == "knowledge_summary")
    )
    if job is None:
        raise AppError(404, "SUMMARY_JOB_NOT_FOUND", f"摘要任务 #{job_id} 不存在")
    if job.status not in TERMINAL_JOB_STATUSES or job.status == "succeeded":
        raise AppError(409, "SUMMARY_JOB_NOT_RETRYABLE", f"当前任务状态为 {job.status}，仅允许重试失败/取消/超时的任务")
    raw_req = dict((job.payload or {}).get("request") or {})
    raw_req["force_regenerate"] = True
    raw_req["idempotency_key"] = None
    retry_req = SummaryJobCreateRequest.model_validate(raw_req)
    return enqueue_summary_job(db, auth, project_id, retry_req, auto_dispatch=auto_dispatch)
