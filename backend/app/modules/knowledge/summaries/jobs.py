"""摘要后台任务预览、幂等入队、多批续跑、串行修订分配与安全取消门面（IC01/IC02/IC03/IC06）。"""
from __future__ import annotations

import hashlib
import uuid
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import TERMINAL_JOB_STATUSES, Job
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSummary
from app.modules.knowledge.summaries.budget import SummaryBudgetExceededError, SummaryBudgetPolicy, plan_budget
from app.modules.knowledge.summaries.checkpoints import carry_forward_checkpoints
from app.modules.knowledge.summaries.continuation import (
    build_continuation_idempotency_key,
    build_continuation_state,
    build_continue_request_payload,
    extract_job_continuation_state,
    find_existing_continuation_job,
    resolve_parent_continuation,
)
from app.modules.knowledge.summaries.manifest import (
    DEFAULT_MAX_BATCH_DOCUMENTS,
    HARD_MAX_BATCH_DOCUMENTS,
    ScopePlan,
    build_manifest_for_units,
    canonical_hash,
    resolve_scope_plan,
)
from app.modules.knowledge.summaries.model_binding import load_model_pricing, resolve_effective_summary_model
from app.modules.knowledge.summaries.publication import acquire_scope_advisory_lock
from app.modules.knowledge.summaries.schemas import (
    SummaryJobContinueRequest,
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
    "DEFAULT_MAX_BATCH_DOCUMENTS", "HARD_MAX_BATCH_DOCUMENTS",
    "acquire_scope_advisory_lock", "allocate_next_revision", "cancel_summary_job",
    "continue_summary_job", "enqueue_summary_job", "get_summary_job",
    "handle_knowledge_summary_job", "preview_summary_job", "register_summary_job_handler",
    "retry_summary_job", "set_summary_llm_adapter",
]


def _acquire_idempotency_lock(db: Session, idem_key: str) -> None:
    """对幂等键施加事务咨询锁，防止并发相同 idempotency_key 触发唯一约束竞争。"""
    digest = hashlib.sha256(f"ksum_idem:{idem_key}".encode()).digest()[:8]
    db.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": int.from_bytes(digest, "big", signed=True)})


def allocate_next_revision(db: Session, project_id: int, scope_type: str, scope_key: str) -> int:
    """在作用域事务咨询锁保护下串行分配下一连续修订号，杜绝并发修订号碰撞。"""
    acquire_scope_advisory_lock(db, project_id, scope_type, scope_key)
    cur = db.scalar(select(func.max(KnowledgeSummary.revision_number)).where(
        KnowledgeSummary.project_id == project_id, KnowledgeSummary.scope_type == scope_type, KnowledgeSummary.scope_key == scope_key,
    ))
    return int(cur or 0) + 1


def _build_request_fingerprint(
    project_id: int, scope_type: str, scope_key: str, model_config_id: int | None,
    force_regenerate: bool, after_document_id: int | None = None,
) -> str:
    return canonical_hash({
        "project_id": int(project_id), "scope_type": scope_type, "scope_key": scope_key,
        "model_config_id": model_config_id, "force_regenerate": bool(force_regenerate),
        "after_document_id": after_document_id,
    })


def _extract_existing_fingerprint(job: Job) -> str:
    payload = job.payload or {}
    stored = payload.get("request_fingerprint")
    if isinstance(stored, str) and stored:
        return stored
    raw_req = payload.get("request") or {}
    return _build_request_fingerprint(
        job.project_id, str(payload.get("scope_type") or ""), str(payload.get("scope_key") or ""),
        payload.get("model_config_id"), bool(raw_req.get("force_regenerate", False)), raw_req.get("after_document_id"),
    )


def _resolve_org_for_submission(
    db: Session, auth: AuthContext, project_id: int, kb_id: int | None, *, internal_auto_summary: bool, internal_continuation: bool
) -> int:
    """校验交互角色或受限内部服务上下文（自动摘要/自动续批不依赖原上传者保持在线角色）。"""
    if not internal_auto_summary and not internal_continuation:
        return require_project_role(db, auth, project_id, min_role="tester")[0]
    from app.modules.projects.models import Project

    project = db.get(Project, project_id)
    if project is None or project.deleted_at is not None or project.archived_at is not None:
        raise AppError(404, "PROJECT_NOT_FOUND", "项目不存在或已归档")
    if internal_auto_summary:
        if kb_id is None:
            raise AppError(422, "KB_ID_REQUIRED", "自动摘要必须绑定有效知识库")
        kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == kb_id, KnowledgeBase.project_id == project_id, KnowledgeBase.deleted_at.is_(None)))
        if kb is None or not bool((kb.summary_config_json or {}).get("auto_summarize", False)):
            raise AppError(409, "AUTO_SUMMARY_DISABLED", "知识库未开启自动摘要或已删除")
    return int(project.organization_id)


def _job_to_out(db: Session, job: Job, *, deduplicated: bool = False) -> SummaryJobOut:
    rows = list(db.scalars(select(KnowledgeSummary).where(KnowledgeSummary.job_id == job.id).order_by(KnowledgeSummary.id.asc())).all())
    usage = dict(job.usage_json or {})
    policy = (job.effective_config_json or {}).get("budget_policy")
    budget_view = {
        "policy": dict(policy) if isinstance(policy, dict) else {},
        "usage": usage,
        "budget_exceeded": bool(usage.get("budget_exceeded") or (job.result_summary or {}).get("budget_exhausted", False)),
        "limit_kind": str(usage.get("limit_kind") or ""),
    }
    return SummaryJobOut(
        job_id=job.id, project_id=job.project_id, parent_job_id=job.parent_job_id, root_job_id=job.root_job_id,
        status=job.status, phase=job.phase, progress=job.progress, deduplicated=deduplicated,
        summary_ids=[r.id for r in rows],
        coverage_processed=sum(int(r.coverage_processed or 0) for r in rows),
        coverage_total=sum(int(r.coverage_total or 0) for r in rows),
        error_message=job.error_message, usage=usage, budget=budget_view,
        continuation=extract_job_continuation_state(job), result_summary=dict(job.result_summary or {}),
        created_at=job.created_at, started_at=job.started_at, finished_at=job.finished_at,
    )


def preview_summary_job(db: Session, auth: AuthContext, project_id: int, req: SummaryJobPreviewRequest) -> SummaryJobPreviewOut:
    """零模型调用预览摘要全量授权范围、分批游标、预算计划与模型可用性。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    plan = resolve_scope_plan(db, project_id, req)
    binding = resolve_effective_summary_model(db, org_id, kb=plan.kb, override_model_id=req.model_config_id)
    pricing = load_model_pricing(db, binding.model_config_id)

    total_sections = sum(len(v) for v in plan.sections_by_doc.values())
    total_chars = sum(len(s.normalized_text or "") for secs in plan.sections_by_doc.values() for s in secs) or sum(len(d.content or "") for d in plan.docs)
    policy = SummaryBudgetPolicy.from_kb_config(plan.kb.summary_config_json if plan.kb is not None else None, pricing=pricing)
    budget_plan = plan_budget(
        policy, source_chars=total_chars,
        partition_count=max(1, total_sections if total_sections > 0 else plan.selected_count),
        reduction_calls=1 if (req.scope_type in ("topic", "base") or total_sections > 1) else 0,
    )
    warnings: list[str] = []
    if plan.remaining_count > 0:
        warnings.append(f"匹配文档超出单批上限（{plan.batch_size} 篇），本批已选 {plan.selected_count} 篇，剩余 {plan.remaining_count} 篇可续批。")
    if total_sections == 0:
        warnings.append("目标文档尚未生成活跃阅读章节投影，执行前需先完成解析与投影构建。")
    if not binding.available:
        warnings.append(binding.unavailable_reason or "未配置可用对话模型，将回退确定性原文抽取兜底。")
    if not budget_plan.get("within_policy", True):
        warnings.extend(budget_plan.get("violations") or [])

    return SummaryJobPreviewOut(
        scope_type=req.scope_type, scope_key=plan.scope_key, document_count=plan.selected_count,
        section_count=total_sections, estimated_input_tokens=max(1, total_chars // 2), max_batch_documents=plan.batch_size,
        truncated_document_count=plan.remaining_count, manifest_digest=plan.full_manifest_hash,
        model_available=binding.available, model_name=binding.model_name, model_fingerprint=binding.fingerprint,
        will_use_extractive_fallback=not binding.available, warnings=warnings,
        total_authorized=plan.total_authorized, selected_count=plan.selected_count, remaining_count=plan.remaining_count,
        batch_size=plan.batch_size, scope_mode=plan.scope_mode, continuation_available=plan.continuation_available,
        budget_plan=budget_plan,
    )


def _build_idempotency_key(project_id: int, req: SummaryJobCreateRequest, manifest_digest: str, model_fp: str) -> str:
    if req.idempotency_key:
        return req.idempotency_key[:120]
    model_tag = model_fp or "extractive"
    if req.force_regenerate:
        return f"ksum:{project_id}:{req.scope_type}:{manifest_digest[:12]}:{uuid.uuid4().hex[:8]}"[:120]
    return f"ksum:{project_id}:{req.scope_type}:{manifest_digest[:16]}:{model_tag[:16]}"[:120]


def _persist_queued_revisions(
    db: Session, *, project_id: int, user_id: int | None, job_id: int, req: SummaryJobCreateRequest,
    plan: ScopePlan, model_config_id: int | None, model_fingerprint: str, idem_key: str,
) -> list[KnowledgeSummary]:
    targets: list[tuple[str, KnowledgeDocument | None, int | None, dict[str, Any], str]] = []
    kb_id = plan.kb.id if plan.kb is not None else None
    if req.scope_type == "document" and len(plan.docs) > 1:
        for doc in plan.docs:
            d_key = f"doc:{doc.id}:v{doc.current_version}"
            member = next((m for m in plan.all_members if m["document_id"] == doc.id), None)
            d_manifest, d_hash = build_manifest_for_units(
                "document", d_key, [doc], {doc.id: plan.sections_by_doc.get(doc.id, [])},
                all_members=[member] if member else None, total_authorized=1, batch_size=1, scope_mode="explicit_subset",
            )
            targets.append((d_key, doc, None, d_manifest, d_hash))
    else:
        doc_ref = plan.docs[0] if req.scope_type in ("section", "document") else None
        sec_ref = req.section_id if req.scope_type == "section" else None
        targets.append((plan.scope_key, doc_ref, sec_ref, plan.full_manifest, plan.full_manifest_hash))

    created: list[KnowledgeSummary] = []
    for t_key, doc_ref, sec_ref, t_manifest, t_hash in sorted(targets, key=lambda item: item[0]):
        rev_no = allocate_next_revision(db, project_id, req.scope_type, t_key)
        proj_rev = plan.sections_by_doc[doc_ref.id][0].projection_revision if (doc_ref and plan.sections_by_doc.get(doc_ref.id)) else ""
        row = KnowledgeSummary(
            project_id=project_id, knowledge_base_id=kb_id if kb_id is not None else (doc_ref.knowledge_base_id if doc_ref else None),
            scope_type=req.scope_type, scope_key=t_key,
            document_id=doc_ref.id if doc_ref else None, document_version=doc_ref.current_version if doc_ref else None,
            section_id=sec_ref, projection_revision=proj_rev, revision_number=rev_no, is_current=False,
            input_manifest_hash=t_hash, source_manifest_json=t_manifest, prompt_version=PROMPT_VERSION,
            output_schema_version=1, model_config_id=model_config_id, model_fingerprint=model_fingerprint,
            idempotency_fingerprint=idem_key, generation_status="queued", review_status="not_reviewed",
            job_id=job_id, created_by=user_id,
        )
        db.add(row)
        created.append(row)
    db.flush()
    return created


def _resolve_binding_and_policy(
    db: Session, org_id: int, plan: ScopePlan, req: SummaryJobCreateRequest, budget_override: dict[str, Any] | None
) -> tuple[Any, SummaryBudgetPolicy]:
    """解析有效对话模型绑定、真实模型定价与冻结预算策略（未知定价+费用上限时提前阻断）。"""
    binding = resolve_effective_summary_model(db, org_id, kb=plan.kb, override_model_id=req.model_config_id)
    pricing = load_model_pricing(db, binding.model_config_id)
    kb_cfg = plan.kb.summary_config_json if (plan.kb is not None and isinstance(plan.kb.summary_config_json, dict)) else {}
    policy = SummaryBudgetPolicy.from_kb_config({**kb_cfg, **(budget_override or {})}, pricing=pricing)
    if policy.max_cost_usd is not None and policy.max_cost_usd > 0 and not policy.pricing_known and binding.available and not req.allow_extractive_fallback:
        raise SummaryBudgetExceededError("已配置费用上限但模型单价未知，已阻断付费摘要任务入队", limit_kind="pricing_unknown")
    return binding, policy


def _validate_expected_digest(req: SummaryJobCreateRequest, plan: ScopePlan) -> None:
    if req.expected_manifest_digest and req.expected_manifest_digest not in (plan.full_manifest_hash, plan.scope_digest):
        raise AppError(
            409, "MANIFEST_DIGEST_MISMATCH", "摘要范围或源文档已变更，请刷新预览后重新提交",
            details={
                "expected_manifest_digest": req.expected_manifest_digest, "current_manifest_digest": plan.full_manifest_hash,
                "scope_digest": plan.scope_digest, "total_authorized": plan.total_authorized,
                "selected_count": plan.selected_count, "remaining_count": plan.remaining_count,
            },
        )


def enqueue_summary_job(
    db: Session, auth: AuthContext, project_id: int, req: SummaryJobCreateRequest, *,
    auto_dispatch: bool = True, internal_auto_summary: bool = False, internal_continuation: bool = False,
    trigger_source: str = "manual", budget_override: dict[str, Any] | None = None,
    inherit_checkpoints_from_job: Job | None = None,
) -> SummaryJobOut:
    """幂等提交摘要生成任务，强绑定预算策略、全量范围清单与多批续跑游标。"""
    org_id = _resolve_org_for_submission(
        db, auth, project_id, req.knowledge_base_id,
        internal_auto_summary=internal_auto_summary, internal_continuation=internal_continuation,
    )
    plan = resolve_scope_plan(db, project_id, req)
    _validate_expected_digest(req, plan)
    parent_job, root_job_id, run_id, frozen_digest, p_cont, _ = resolve_parent_continuation(
        db, project_id, req.parent_job_id, plan
    )
    if root_job_id is not None and req.after_document_id is not None:
        existing_cont = find_existing_continuation_job(db, project_id=project_id, root_job_id=root_job_id, after_document_id=req.after_document_id)
        if existing_cont is not None:
            return _job_to_out(db, existing_cont, deduplicated=True)

    binding, policy = _resolve_binding_and_policy(db, org_id, plan, req, budget_override)
    idem_key = (
        build_continuation_idempotency_key(root_job_id, req.after_document_id)
        if (root_job_id is not None and req.after_document_id is not None and not req.idempotency_key)
        else _build_idempotency_key(project_id, req, plan.full_manifest_hash, binding.fingerprint)
    )
    req_fp = _build_request_fingerprint(project_id, req.scope_type, plan.scope_key, binding.model_config_id, req.force_regenerate, req.after_document_id)

    _acquire_idempotency_lock(db, idem_key)
    cont_state = build_continuation_state(
        run_id=run_id, root_job_id=root_job_id, parent_job_id=parent_job.id if parent_job else None,
        scope_key=plan.scope_key, frozen_manifest_digest=frozen_digest, plan=plan, auto_continue=req.auto_continue,
        completed_doc_ids=p_cont.get("completed_doc_ids"), failed_doc_ids=p_cont.get("failed_doc_ids"),
        partial_doc_ids=p_cont.get("partial_doc_ids"),
    )
    job_payload = {
        "request": req.model_dump(mode="json"), "request_fingerprint": req_fp, "organization_id": org_id,
        "scope_type": req.scope_type, "scope_key": plan.scope_key, "manifest_digest": plan.full_manifest_hash,
        "frozen_manifest_digest": frozen_digest, "total_authorized": plan.total_authorized,
        "selected_count": plan.selected_count, "remaining_count": plan.remaining_count,
        "allow_extractive_fallback": req.allow_extractive_fallback, "model_config_id": binding.model_config_id,
        "knowledge_base_id": plan.kb.id if plan.kb is not None else req.knowledge_base_id,
        "trigger_source": "auto_summary" if internal_auto_summary else trigger_source, "continuation": cont_state,
    }
    user_ref = auth.user_id if (auth.user_id and auth.user_id > 0) else None
    job, deduplicated = execution_engine.submit_job(
        db, org_id=org_id, project_id=project_id, job_type="knowledge_summary", user_id=user_ref,
        payload=job_payload, concurrency_key=f"ksum:{project_id}", idempotency_key=idem_key,
        is_idempotent=True, auto_dispatch=False, commit=False,
    )
    if deduplicated:
        if job.project_id != project_id or _extract_existing_fingerprint(job) != req_fp:
            db.rollback()
            raise AppError(409, "IDEMPOTENCY_CONFLICT", "幂等键已被其他范围、模型或参数的摘要任务占用，请更换 idempotency_key")
        db.commit()
        return _job_to_out(db, job, deduplicated=True)

    eff_root_id = root_job_id or job.id
    job.parent_job_id, job.root_job_id = (parent_job.id if parent_job else None), eff_root_id
    job.effective_config_json = {"budget_policy": policy.to_dict()}
    if inherit_checkpoints_from_job is not None and isinstance(inherit_checkpoints_from_job.usage_json, dict) and inherit_checkpoints_from_job.usage_json:
        job.usage_json = dict(inherit_checkpoints_from_job.usage_json)
    cont_state["root_job_id"] = eff_root_id
    job.payload = {**job_payload, "continuation": cont_state}
    rs_init: dict[str, Any] = {"continuation": cont_state}
    created_rows = _persist_queued_revisions(
        db, project_id=project_id, user_id=user_ref, job_id=job.id, req=req, plan=plan,
        model_config_id=binding.model_config_id, model_fingerprint=binding.fingerprint, idem_key=idem_key,
    )
    if inherit_checkpoints_from_job is not None:
        carried = carry_forward_checkpoints(db, inherit_checkpoints_from_job, created_rows, binding.fingerprint)
        if carried:
            rs_init["checkpoints"] = carried
    job.result_summary = rs_init
    db.commit()
    if auto_dispatch and job.status == "queued":
        execution_engine.dispatch_pending_jobs()
    db.refresh(job)
    return _job_to_out(db, job, deduplicated=False)


def continue_summary_job(
    db: Session, auth: AuthContext, project_id: int, job_id: int, body: SummaryJobContinueRequest, *,
    auto_dispatch: bool = True, internal_continuation: bool = False,
) -> SummaryJobOut:
    """对存在剩余批次的摘要任务发起幂等续跑（校验游标与成员漂移）。"""
    if not internal_continuation:
        require_project_role(db, auth, project_id, min_role="tester")
    parent = db.scalar(select(Job).where(Job.id == job_id, Job.project_id == project_id, Job.job_type == "knowledge_summary"))
    if parent is None:
        raise AppError(404, "SUMMARY_JOB_NOT_FOUND", f"摘要任务 #{job_id} 不存在")
    cont = extract_job_continuation_state(parent)
    next_after = cont.get("next_after_document_id")
    if not cont.get("continuation_available") or next_after is None or int(cont.get("remaining_count") or 0) <= 0:
        raise AppError(409, "CONTINUATION_NOT_AVAILABLE", "该摘要任务不存在可继续执行的剩余批次")
    root_id = int(parent.root_job_id or parent.id)
    existing = find_existing_continuation_job(db, project_id=project_id, root_job_id=root_id, after_document_id=int(next_after))
    if existing is not None:
        return _job_to_out(db, existing, deduplicated=True)

    raw_req = build_continue_request_payload(parent, root_id=root_id, next_after=int(next_after), body=body)
    return enqueue_summary_job(
        db, auth, project_id, SummaryJobCreateRequest.model_validate(raw_req), auto_dispatch=auto_dispatch,
        internal_continuation=internal_continuation, budget_override=body.budget_override,
    )


def get_summary_job(db: Session, auth: AuthContext, project_id: int, job_id: int) -> SummaryJobOut:
    """查询摘要任务执行进度、覆盖度、预算与续跑状态。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    job = db.scalar(select(Job).where(Job.id == job_id, Job.project_id == project_id, Job.job_type == "knowledge_summary"))
    if job is None:
        raise AppError(404, "SUMMARY_JOB_NOT_FOUND", f"摘要任务 #{job_id} 不存在")
    return _job_to_out(db, job)


def cancel_summary_job(
    db: Session, auth: AuthContext, project_id: int, job_id: int, *, reason: str = "用户主动取消摘要任务"
) -> SummaryJobOut:
    """按全局确定性锁序（Job FOR UPDATE -> scope advisory lock -> KnowledgeSummary FOR UPDATE）取消任务。"""
    require_project_role(db, auth, project_id, min_role="tester")
    job = db.scalar(select(Job).where(Job.id == job_id, Job.project_id == project_id, Job.job_type == "knowledge_summary"))
    if job is None:
        raise AppError(404, "SUMMARY_JOB_NOT_FOUND", f"摘要任务 #{job_id} 不存在")
    job = execution_engine.request_cancel_job(db, project_id=project_id, job_id=job_id, reason=reason)

    locked_job = db.scalar(select(Job).where(Job.id == job_id, Job.project_id == project_id).with_for_update())
    if locked_job is not None:
        scopes = sorted(set(db.execute(select(KnowledgeSummary.scope_type, KnowledgeSummary.scope_key).where(KnowledgeSummary.job_id == job_id, KnowledgeSummary.project_id == project_id)).all()))
        for s_type, s_key in scopes:
            acquire_scope_advisory_lock(db, project_id, s_type, s_key)
        rows = list(db.scalars(select(KnowledgeSummary).where(
            KnowledgeSummary.job_id == job_id, KnowledgeSummary.project_id == project_id, KnowledgeSummary.generation_status.in_(("queued", "running")),
        ).order_by(KnowledgeSummary.id.asc()).with_for_update()).all())
        for row in rows:
            row.generation_status, row.is_current = "cancelled", False
            row.failure_category, row.failure_message = "cancelled", reason[:500]
        db.commit()
    return _job_to_out(db, job)


def retry_summary_job(
    db: Session, auth: AuthContext, project_id: int, job_id: int, *, auto_dispatch: bool = True
) -> SummaryJobOut:
    """对已终态（failed/cancelled/timed_out）的摘要任务创建新修订并继承匹配的分片检查点。"""
    require_project_role(db, auth, project_id, min_role="tester")
    job = db.scalar(select(Job).where(Job.id == job_id, Job.project_id == project_id, Job.job_type == "knowledge_summary"))
    if job is None:
        raise AppError(404, "SUMMARY_JOB_NOT_FOUND", f"摘要任务 #{job_id} 不存在")
    if job.status not in TERMINAL_JOB_STATUSES or job.status == "succeeded":
        raise AppError(409, "SUMMARY_JOB_NOT_RETRYABLE", f"当前任务状态为 {job.status}，仅允许重试失败/取消/超时的任务")
    raw_req = dict((job.payload or {}).get("request") or {})
    raw_req["force_regenerate"], raw_req["idempotency_key"] = True, None
    return enqueue_summary_job(
        db, auth, project_id, SummaryJobCreateRequest.model_validate(raw_req),
        auto_dispatch=auto_dispatch, inherit_checkpoints_from_job=job,
    )
