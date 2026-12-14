"""摘要后台任务预览、幂等入队、状态查询与取消/重试门面。"""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import TERMINAL_JOB_STATUSES, Job
from app.modules.knowledge.models import KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSummary
from app.modules.knowledge.summaries.manifest import (
    DEFAULT_MAX_BATCH_DOCUMENTS,
    HARD_MAX_BATCH_DOCUMENTS,
    build_manifest_for_units,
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
    handle_knowledge_summary_job,
    register_summary_job_handler,
    set_summary_llm_adapter,
)

__all__ = [
    "DEFAULT_MAX_BATCH_DOCUMENTS",
    "HARD_MAX_BATCH_DOCUMENTS",
    "cancel_summary_job",
    "enqueue_summary_job",
    "get_summary_job",
    "handle_knowledge_summary_job",
    "preview_summary_job",
    "register_summary_job_handler",
    "retry_summary_job",
    "set_summary_llm_adapter",
]


def preview_summary_job(
    db: Session,
    auth: AuthContext,
    project_id: int,
    req: SummaryJobPreviewRequest,
) -> SummaryJobPreviewOut:
    """零模型调用预览摘要范围、批量截断提示、输入 Token 估算与模型可用性。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    scope_key, kb, docs, sections_by_doc, truncated = resolve_scope_units(db, project_id, req)
    _, manifest_digest = build_manifest_for_units(req.scope_type, scope_key, docs, sections_by_doc)
    binding = resolve_effective_summary_model(db, org_id, kb=kb, override_model_id=req.model_config_id)

    total_sections = sum(len(v) for v in sections_by_doc.values())
    total_chars = sum(len(s.normalized_text or "") for secs in sections_by_doc.values() for s in secs)
    if total_chars == 0:
        total_chars = sum(len(d.content or "") for d in docs)
    est_tokens = max(1, total_chars // 2)

    warnings: list[str] = []
    if truncated > 0:
        warnings.append(f"匹配文档超出单批上限（{req.max_batch_documents} 篇），已截断 {truncated} 篇。")
    if total_sections == 0:
        warnings.append("目标文档尚未生成活跃阅读章节投影，执行前需先完成解析与投影构建。")
    if not binding.available:
        warnings.append(binding.unavailable_reason or "未配置可用对话模型，将回退确定性原文抽取兜底。")

    return SummaryJobPreviewOut(
        scope_type=req.scope_type,
        scope_key=scope_key,
        document_count=len(docs),
        section_count=total_sections,
        estimated_input_tokens=est_tokens,
        max_batch_documents=min(req.max_batch_documents, HARD_MAX_BATCH_DOCUMENTS),
        truncated_document_count=truncated,
        manifest_digest=manifest_digest,
        model_available=binding.available,
        model_name=binding.model_name,
        model_fingerprint=binding.fingerprint,
        will_use_extractive_fallback=not binding.available,
        warnings=warnings,
    )


def _next_revision_number(db: Session, project_id: int, scope_type: str, scope_key: str) -> int:
    current_max = db.scalar(
        select(func.max(KnowledgeSummary.revision_number)).where(
            KnowledgeSummary.project_id == project_id,
            KnowledgeSummary.scope_type == scope_type,
            KnowledgeSummary.scope_key == scope_key,
        )
    )
    return int(current_max or 0) + 1


def _job_to_out(db: Session, job: Job, *, deduplicated: bool = False) -> SummaryJobOut:
    rows = list(db.scalars(select(KnowledgeSummary).where(KnowledgeSummary.job_id == job.id)).all())
    processed = sum(int(r.coverage_processed or 0) for r in rows)
    total = sum(int(r.coverage_total or 0) for r in rows)
    return SummaryJobOut(
        job_id=job.id,
        project_id=job.project_id,
        status=job.status,
        phase=job.phase,
        progress=job.progress,
        deduplicated=deduplicated,
        summary_ids=[r.id for r in rows],
        coverage_processed=processed,
        coverage_total=total,
        error_message=job.error_message,
        usage=dict(job.usage_json or {}),
        result_summary=dict(job.result_summary or {}),
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
    )


def _build_idempotency_key(
    project_id: int,
    req: SummaryJobCreateRequest,
    manifest_digest: str,
    model_fp: str,
) -> str:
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

    for t_key, doc_ref, sec_ref, t_manifest, t_hash in targets:
        rev_no = _next_revision_number(db, project_id, req.scope_type, t_key)
        proj_rev = (
            sections_by_doc[doc_ref.id][0].projection_revision
            if doc_ref is not None and sections_by_doc.get(doc_ref.id)
            else ""
        )
        db.add(
            KnowledgeSummary(
                project_id=project_id,
                knowledge_base_id=kb_id if kb_id is not None else (doc_ref.knowledge_base_id if doc_ref else None),
                scope_type=req.scope_type,
                scope_key=t_key,
                document_id=doc_ref.id if doc_ref is not None else None,
                document_version=doc_ref.current_version if doc_ref is not None else None,
                section_id=sec_ref,
                projection_revision=proj_rev,
                revision_number=rev_no,
                is_current=False,
                input_manifest_hash=t_hash,
                source_manifest_json=t_manifest,
                prompt_version=PROMPT_VERSION,
                output_schema_version=1,
                model_config_id=model_config_id,
                model_fingerprint=model_fingerprint,
                idempotency_fingerprint=idem_key,
                generation_status="queued",
                review_status="not_reviewed",
                job_id=job_id,
                created_by=user_id,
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
    """幂等提交摘要生成任务，并在派发前于事务内持久化不可变清单与 queued 修订。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    scope_key, kb, docs, sections_by_doc, _ = resolve_scope_units(db, project_id, req)
    manifest, manifest_digest = build_manifest_for_units(req.scope_type, scope_key, docs, sections_by_doc)
    binding = resolve_effective_summary_model(db, org_id, kb=kb, override_model_id=req.model_config_id)
    idem_key = _build_idempotency_key(project_id, req, manifest_digest, binding.fingerprint)

    job_payload = {
        "request": req.model_dump(mode="json"),
        "organization_id": org_id,
        "scope_type": req.scope_type,
        "scope_key": scope_key,
        "manifest_digest": manifest_digest,
        "allow_extractive_fallback": req.allow_extractive_fallback,
        "model_config_id": binding.model_config_id,
        "knowledge_base_id": kb.id if kb is not None else req.knowledge_base_id,
    }
    job, deduplicated = execution_engine.submit_job(
        db,
        org_id=org_id,
        project_id=project_id,
        job_type="knowledge_summary",
        user_id=auth.user_id,
        payload=job_payload,
        concurrency_key=f"ksum:{project_id}",
        idempotency_key=idem_key,
        is_idempotent=True,
        auto_dispatch=False,
        commit=False,
    )
    if deduplicated:
        db.commit()
        return _job_to_out(db, job, deduplicated=True)

    _persist_queued_revisions(
        db,
        project_id=project_id,
        user_id=auth.user_id,
        job_id=job.id,
        req=req,
        scope_key=scope_key,
        kb_id=kb.id if kb is not None else None,
        docs=docs,
        sections_by_doc=sections_by_doc,
        manifest=manifest,
        manifest_digest=manifest_digest,
        model_config_id=binding.model_config_id,
        model_fingerprint=binding.fingerprint,
        idem_key=idem_key,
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
    db: Session,
    auth: AuthContext,
    project_id: int,
    job_id: int,
    *,
    reason: str = "用户主动取消摘要任务",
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
    db: Session,
    auth: AuthContext,
    project_id: int,
    job_id: int,
    *,
    auto_dispatch: bool = True,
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
