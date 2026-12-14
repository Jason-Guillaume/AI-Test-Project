"""知识库持久化异步索引与安全代际重建调度器（统一接入 ExecutionEngine / RQ 队列）。

核心保障：
- 替代进程内 FastAPI BackgroundTasks，所有长时索引与批量重建均由 PostgreSQL Job + RQ 执行；
- 代际安全重建：新代际切片以 `is_active=False` 分批落库，全量校验通过后原子切换 `active_index_generation`
  并安全退役旧代际；失败或取消时立即回滚清理未发布代际，旧活跃索引全程零中断；
- 支持租约续期心跳、取消检测、项目级互斥 `concurrency_key` 与代际围栏防并发冲突。
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.engine import ExecutionContext, JobExecutionOutcome, execution_engine
from app.modules.execution.models import Job
from app.modules.knowledge.embedding import resolve_effective_embedding_model
from app.modules.knowledge.indexing import index_document_pipeline
from app.modules.knowledge.kb_ops import resolve_kb
from app.modules.knowledge.models import KnowledgeBase, KnowledgeChunk, KnowledgeDocument
from app.modules.knowledge.reader.projection import build_document_projection
from app.modules.knowledge.reader_models import KnowledgeSection
from app.modules.knowledge.schemas import RebuildPreviewOut, RebuildRequest, RebuildStartOut
from app.modules.knowledge.summaries.auto_scheduler import (
    record_auto_summary_intent,
    schedule_auto_summary_after_commit,
)
from app.modules.system.service import record_audit

logger = logging.getLogger(__name__)


def _cleanup_staging_generation(db: Session, *, kb_id: int, generation: int) -> None:
    """失败或取消时回滚清理尚未发布的代际切片，确保旧活跃索引不受影响。"""
    db.execute(
        delete(KnowledgeChunk).where(
            KnowledgeChunk.knowledge_base_id == kb_id,
            KnowledgeChunk.index_generation == generation,
            KnowledgeChunk.is_active.is_(False),
        )
    )
    db.commit()


def _publish_generation_atomically(
    db: Session,
    *,
    kb: KnowledgeBase,
    expected_base_gen: int,
    next_gen: int,
    doc_results: list[tuple[int, dict[str, Any]]],
    final_fp: str,
    final_dim: int | None,
    final_model: str,
    final_model_id: int | None,
) -> bool:
    """带代际围栏的原子发布：若期间发生其他发布则安全放弃并清理暂存切片。"""
    db.refresh(kb)
    if kb.active_index_generation != expected_base_gen:
        return False

    now = datetime.now(UTC)
    db.execute(
        update(KnowledgeChunk)
        .where(KnowledgeChunk.knowledge_base_id == kb.id, KnowledgeChunk.index_generation == next_gen)
        .values(is_active=True)
    )
    db.execute(
        update(KnowledgeChunk)
        .where(KnowledgeChunk.knowledge_base_id == kb.id, KnowledgeChunk.index_generation != next_gen)
        .values(is_active=False)
    )
    for doc_id, res in doc_results:
        doc = db.get(KnowledgeDocument, doc_id)
        if doc is None or doc.deleted_at is not None:
            continue
        doc.chunk_count = int(res["chunk_count"])
        doc.vector_chunk_count = int(res["vector_chunk_count"])
        doc.parse_status = "parsed"
        doc.keyword_status = "indexed"
        doc.vector_status = str(res["vector_status"])
        doc.parser_used = str(res["parser_used"])
        doc.chunker_used = str(res["chunker_used"])
        doc.index_generation = next_gen
        doc.embedding_fingerprint = str(res["embedding_fingerprint"] or "")
        doc.index_status = "indexed"
        doc.index_error = ""
        doc.indexed_at = now
        doc.updated_at = now
        active_src_hash = db.scalar(
            select(KnowledgeSection.source_content_hash)
            .where(
                KnowledgeSection.document_id == doc.id,
                KnowledgeSection.document_version == doc.current_version,
                KnowledgeSection.is_active.is_(True),
            )
            .limit(1)
        )
        if active_src_hash is None or (doc.content_hash and active_src_hash != doc.content_hash):
            build_document_projection(db, doc)

    kb.active_index_generation = next_gen
    kb.active_embedding_fingerprint = final_fp
    kb.active_embedding_dim = final_dim
    kb.active_embedding_model = final_model
    kb.active_embedding_model_id = final_model_id
    kb.rebuild_required = False
    kb.rebuild_reason = ""
    kb.updated_at = now
    # 安全退役旧代际未激活切片
    db.execute(
        delete(KnowledgeChunk).where(
            KnowledgeChunk.knowledge_base_id == kb.id,
            KnowledgeChunk.index_generation < next_gen,
            KnowledgeChunk.is_active.is_(False),
        )
    )
    db.commit()
    return True


def execute_knowledge_index_job(job_id: int, ctx: ExecutionContext) -> JobExecutionOutcome:
    """RQ / ExecutionEngine 单文档异步索引执行器（支持取消检测与租约续期）。"""
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None:
            return JobExecutionOutcome(status="failed", error_message="任务记录不存在")
        payload = job.payload or {}
        doc_id = int(payload.get("document_id") or 0)
        expected_version = payload.get("version")
        reparse = bool(payload.get("reparse_from_artifact", False))
        force_reembed = bool(payload.get("force_reembed", False))
        trigger_event = str(payload.get("trigger_event") or "document_updated")
        source_or_scope_changed = bool(payload.get("source_or_scope_changed", True))
        org_id = job.organization_id
        user_id = job.triggered_by

        if ctx.is_cancel_requested():
            return JobExecutionOutcome(status="cancelled", error_message="任务在执行前已取消")

        doc = db.get(KnowledgeDocument, doc_id)
        if doc is None or doc.deleted_at is not None:
            return JobExecutionOutcome(status="succeeded", result_summary={"skipped": "document_missing_or_deleted"})
        if expected_version is not None and int(expected_version) != int(doc.current_version):
            return JobExecutionOutcome(status="succeeded", result_summary={"skipped": "stale_document_version"})

        ctx.heartbeat(progress=15)
        try:
            res = index_document_pipeline(
                db,
                doc=doc,
                org_id=org_id,
                user_id=user_id,
                reparse_from_artifact=reparse,
                force_reembed=force_reembed,
                job_id=job_id,
                manage_job=False,
            )
            effective_changed = source_or_scope_changed or bool(res.get("projection_changed"))
            proj_rev = str(res.get("projection_revision") or "")
            still_current = doc.deleted_at is None and (expected_version is None or int(expected_version) == int(doc.current_version))
            if still_current:
                record_auto_summary_intent(
                    db, doc=doc, projection_revision=proj_rev, trigger_event=trigger_event, source_or_scope_changed=effective_changed
                )
            db.commit()
            db.refresh(doc)
            if doc.deleted_at is None and (expected_version is None or int(expected_version) == int(doc.current_version)):
                res["auto_summary"] = schedule_auto_summary_after_commit(
                    db, doc=doc, org_id=org_id, user_id=user_id, trigger_event=trigger_event,
                    source_or_scope_changed=effective_changed, projection_revision=proj_rev,
                )
            ctx.heartbeat(progress=100)
            return JobExecutionOutcome(status="succeeded", result_summary=res)
        except Exception as exc:  # noqa: BLE001
            db.commit()
            return JobExecutionOutcome(status="failed", error_message=getattr(exc, "message", str(exc))[:1000])


def _stage_rebuild_documents(
    db: Session,
    *,
    job: Job,
    docs: list[KnowledgeDocument],
    ctx: ExecutionContext,
    kb_id: int,
    next_gen: int,
    force_reembed: bool,
    backfill_only: bool,
    batch_size: int,
) -> tuple[bool, list[tuple[int, dict[str, Any]]], dict[str, Any]]:
    """分批离线构建新代际切片，支持取消检测与租约续期心跳。"""
    doc_results: list[tuple[int, dict[str, Any]]] = []
    meta: dict[str, Any] = {"fp": "", "dim": None, "model": "", "model_id": None}
    total = len(docs)
    for idx, doc in enumerate(docs, start=1):
        if ctx.is_cancel_requested():
            _cleanup_staging_generation(db, kb_id=kb_id, generation=next_gen)
            return True, doc_results, meta
        doc_force = force_reembed and not (backfill_only and doc.vector_status == "indexed")
        res = index_document_pipeline(
            db, doc=doc, org_id=job.organization_id, user_id=job.triggered_by,
            reparse_from_artifact=bool(doc.artifact_id), force_reembed=doc_force,
            target_generation=next_gen, stage_inactive=True, manage_job=False,
        )
        doc_results.append((doc.id, res))
        if res.get("embedding_fingerprint"):
            meta = {
                "fp": str(res["embedding_fingerprint"]),
                "dim": res.get("embedding_dim"),
                "model": str(res.get("embedding_model") or ""),
                "model_id": res.get("embedding_model_id"),
            }
        if idx % batch_size == 0 or idx == total:
            db.commit()
            ctx.heartbeat(progress=min(90, int(idx * 90 / total)))
    return False, doc_results, meta


def execute_knowledge_rebuild_job(job_id: int, ctx: ExecutionContext) -> JobExecutionOutcome:
    """RQ / ExecutionEngine 知识库安全代际批量重建执行器（分批、可取消、失败自动回滚保留旧索引）。"""
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None:
            return JobExecutionOutcome(status="failed", error_message="重建任务不存在")
        payload = job.payload or {}
        kb_id, expected_base_gen, next_gen = int(payload["knowledge_base_id"]), int(payload["base_generation"]), int(payload["target_generation"])
        kb = db.get(KnowledgeBase, kb_id)
        if kb is None or kb.deleted_at is not None:
            return JobExecutionOutcome(status="failed", error_message="目标知识库不存在或已删除")

        docs = list(
            db.scalars(
                select(KnowledgeDocument)
                .where(KnowledgeDocument.project_id == job.project_id, KnowledgeDocument.knowledge_base_id == kb_id, KnowledgeDocument.deleted_at.is_(None))
                .order_by(KnowledgeDocument.id.asc())
            ).all()
        )
        if not docs:
            kb.rebuild_required, kb.rebuild_reason = False, ""
            db.commit()
            return JobExecutionOutcome(status="succeeded", result_summary={"rebuilt_documents": 0, "generation": kb.active_index_generation})

        try:
            cancelled, doc_results, meta = _stage_rebuild_documents(
                db, job=job, docs=docs, ctx=ctx, kb_id=kb_id, next_gen=next_gen,
                force_reembed=bool(payload.get("force_reembed", True)),
                backfill_only=bool(payload.get("backfill_only", False)),
                batch_size=max(1, int(payload.get("batch_size", 10))),
            )
            if cancelled:
                return JobExecutionOutcome(status="cancelled", error_message="重建任务已取消，旧活跃索引保持不变")

            published = _publish_generation_atomically(
                db, kb=kb, expected_base_gen=expected_base_gen, next_gen=next_gen, doc_results=doc_results,
                final_fp=meta["fp"], final_dim=meta["dim"], final_model=meta["model"], final_model_id=meta["model_id"],
            )
            if not published:
                _cleanup_staging_generation(db, kb_id=kb_id, generation=next_gen)
                return JobExecutionOutcome(status="failed", error_message="代际围栏校验失败：重建期间已有新代际发布")
            ctx.heartbeat(progress=100)
            return JobExecutionOutcome(
                status="succeeded",
                result_summary={
                    "knowledge_base_id": kb_id, "published_generation": next_gen,
                    "rebuilt_documents": len(doc_results), "embedding_fingerprint": meta["fp"], "embedding_dim": meta["dim"],
                },
            )
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            _cleanup_staging_generation(db, kb_id=kb_id, generation=next_gen)
            return JobExecutionOutcome(
                status="failed",
                error_message=f"安全代际重建失败并已回滚（旧索引保持可用）：{getattr(exc, 'message', str(exc))}"[:1000],
            )


def preview_kb_rebuild(db: Session, auth: AuthContext, project_id: int, kb_id: int) -> RebuildPreviewOut:
    """预览知识库批量重建或向量回填的影响范围（未确认前不执行任何破坏性重建）。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="viewer")
    kb = resolve_kb(db, project_id=project_id, kb_id=kb_id, user_id=auth.user_id)
    eff_emb, emb_src = resolve_effective_embedding_model(db, organization_id=org_id, kb_model_id=kb.embedding_model_id)
    docs = list(
        db.scalars(
            select(KnowledgeDocument).where(
                KnowledgeDocument.project_id == project_id,
                KnowledgeDocument.knowledge_base_id == kb.id,
                KnowledgeDocument.deleted_at.is_(None),
            )
        ).all()
    )
    kw_only = sum(1 for d in docs if d.vector_status != "indexed")
    stale = sum(1 for d in docs if d.index_generation != kb.active_index_generation)
    warning = (
        "当前未配置可用的 Embedding 模型，重建将仅刷新关键词全文索引"
        if eff_emb is None
        else f"将为 {len(docs)} 篇文档离线构建第 {kb.active_index_generation + 1} 代索引，期间原第 {kb.active_index_generation} 代索引保持在线可检索"
    )
    return RebuildPreviewOut(
        knowledge_base_id=kb.id,
        current_generation=kb.active_index_generation,
        next_generation=kb.active_index_generation + 1,
        current_fingerprint=kb.active_embedding_fingerprint,
        target_model_name=eff_emb.name if eff_emb else "未配置（仅关键词）",
        target_model_id=eff_emb.model_id if eff_emb else "",
        target_model_source=emb_src,
        affected_documents=len(docs),
        keyword_only_documents=kw_only,
        stale_documents=stale,
        requires_confirmation=True,
        warning=warning,
    )


def start_kb_rebuild(
    db: Session, auth: AuthContext, project_id: int, kb_id: int, body: RebuildRequest
) -> RebuildStartOut:
    """经显式确认后，通过统一 ExecutionEngine / RQ 提交知识库代际安全重建任务。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    if not body.confirmed:
        raise AppError(400, "REBUILD_CONFIRMATION_REQUIRED", "批量重建必须先预览影响并显式确认 confirmed=true")
    kb = resolve_kb(db, project_id=project_id, kb_id=kb_id, user_id=auth.user_id)
    affected = len(
        list(
            db.scalars(
                select(KnowledgeDocument.id).where(
                    KnowledgeDocument.project_id == project_id,
                    KnowledgeDocument.knowledge_base_id == kb.id,
                    KnowledgeDocument.deleted_at.is_(None),
                )
            ).all()
        )
    )
    target_gen = kb.active_index_generation + 1
    job, _ = execution_engine.submit_job(
        db,
        org_id=org_id,
        project_id=project_id,
        job_type="knowledge_rebuild",
        user_id=auth.user_id,
        payload={
            "knowledge_base_id": kb.id,
            "base_generation": kb.active_index_generation,
            "target_generation": target_gen,
            "force_reembed": body.force_reembed,
            "backfill_only": body.backfill_only,
            "batch_size": body.batch_size,
        },
        concurrency_key=f"kb-rebuild:{kb.id}",
        is_idempotent=True,
        max_retries=0 if body.run_sync else 2,
        timeout_seconds=1800,
        lease_seconds=120,
        auto_dispatch=not body.run_sync,
    )
    record_audit(
        db,
        action="knowledge.kb.rebuild",
        resource_type="knowledge_base",
        resource_id=kb.id,
        summary=f"发起知识库 #{kb.id} 安全代际重建（gen {kb.active_index_generation} -> {target_gen}，{affected} 篇文档）",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()

    if body.run_sync:
        job.status = "running"
        db.commit()
        execution_engine.run_claimed_job(job.id)
        db.refresh(job)

    return RebuildStartOut(
        knowledge_base_id=kb.id,
        job_id=job.id,
        status=job.status,
        target_generation=target_gen,
        affected_documents=affected,
        message=f"已提交安全代际重建任务 #{job.id}（目标代际 v{target_gen}）",
    )


# 向全局唯一执行引擎注册知识库持久化任务处理器
execution_engine.register_handler("knowledge_index", execute_knowledge_index_job)
execution_engine.register_handler("knowledge_rebuild", execute_knowledge_rebuild_job)
