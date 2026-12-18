"""知识文档版本管理、重解析/重索引、失败重试与回收站维护。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import BackgroundTasks
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.knowledge.document_lifecycle import schedule_or_run_index
from app.modules.knowledge.indexing import (
    activate_document_chunks,
    deactivate_document_chunks,
    index_document_pipeline,
    purge_document_chunks,
)
from app.modules.knowledge.kb_ops import get_doc_or_404
from app.modules.knowledge.models import KnowledgeDocument, KnowledgeDocumentVersion
from app.modules.knowledge.summaries.auto_scheduler import (
    record_auto_summary_intent,
    schedule_auto_summary_after_commit,
)
from app.modules.knowledge.summaries.engine import (
    mark_aggregate_summaries_stale,
    mark_document_summaries_stale,
)
from app.modules.knowledge.summaries.visibility import (
    retire_summaries_for_documents,
    revalidate_restored_document_summaries,
)
from app.modules.system.service import record_audit


def list_document_versions(
    db: Session, auth: AuthContext, project_id: int, document_id: int
) -> list[KnowledgeDocumentVersion]:
    """查询文档的历史版本列表。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    get_doc_or_404(db, project_id=project_id, document_id=document_id, include_deleted=True)
    return list(
        db.scalars(
            select(KnowledgeDocumentVersion)
            .where(KnowledgeDocumentVersion.document_id == document_id)
            .order_by(KnowledgeDocumentVersion.version_number.desc())
        ).all()
    )


def reparse_or_reindex_document(
    db: Session,
    auth: AuthContext,
    project_id: int,
    document_id: int,
    *,
    reparse_from_artifact: bool = False,
    force_reembed: bool = False,
    async_index: bool = False,
    background_tasks: BackgroundTasks | None = None,
) -> KnowledgeDocument:
    """触发文档重新解析或重新向量化索引。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    doc = get_doc_or_404(db, project_id=project_id, document_id=document_id)
    if reparse_from_artifact:
        mark_document_summaries_stale(
            db,
            project_id=project_id,
            document_id=doc.id,
            reason="文档触发重新解析，原文投影可能变化",
        )
        mark_aggregate_summaries_stale(
            db,
            project_id=project_id,
            knowledge_base_id=doc.knowledge_base_id,
            reason=f"文档「{doc.title}」重新解析",
        )
    trigger_event = "document_reparsed" if reparse_from_artifact else "reindex_unchanged"
    idx_res = schedule_or_run_index(
        db,
        doc=doc,
        org_id=org_id,
        user_id=auth.user_id,
        reparse_from_artifact=reparse_from_artifact,
        force_reembed=force_reembed,
        async_index=async_index,
        background_tasks=background_tasks,
        trigger_event=trigger_event,
        source_or_scope_changed=reparse_from_artifact,
    )
    db.refresh(doc)
    if idx_res is not None:
        schedule_auto_summary_after_commit(
            db,
            doc=doc,
            org_id=org_id,
            user_id=auth.user_id,
            trigger_event=trigger_event,
            source_or_scope_changed=reparse_from_artifact or bool(idx_res.get("projection_changed")),
            projection_revision=str(idx_res.get("projection_revision") or ""),
            auth=auth,
        )
    return doc


def retry_failed_documents(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    knowledge_base_id: int | None = None,
) -> dict[str, Any]:
    """重试项目或指定知识库下全部索引失败的文档。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    stmt = select(KnowledgeDocument).where(
        KnowledgeDocument.project_id == project_id,
        KnowledgeDocument.deleted_at.is_(None),
        KnowledgeDocument.index_status == "failed",
    )
    if knowledge_base_id is not None:
        stmt = stmt.where(KnowledgeDocument.knowledge_base_id == knowledge_base_id)
    docs = list(db.scalars(stmt.order_by(KnowledgeDocument.id.asc())).all())
    succeeded_ids: list[int] = []
    failed_items: list[dict[str, Any]] = []
    for doc in docs:
        try:
            res = index_document_pipeline(db, doc=doc, org_id=org_id, user_id=auth.user_id, force_reembed=True)
            proj_rev = str(res.get("projection_revision") or "")
            record_auto_summary_intent(
                db,
                doc=doc,
                projection_revision=proj_rev,
                trigger_event="retry_failed",
                source_or_scope_changed=True,
            )
            db.commit()
            db.refresh(doc)
            schedule_auto_summary_after_commit(
                db,
                doc=doc,
                org_id=org_id,
                user_id=auth.user_id,
                trigger_event="retry_failed",
                source_or_scope_changed=True,
                projection_revision=proj_rev,
                auth=auth,
            )
            succeeded_ids.append(doc.id)
        except Exception as exc:  # noqa: BLE001
            db.commit()
            failed_items.append({"document_id": doc.id, "error": getattr(exc, "message", str(exc))})
    return {"total_retried": len(docs), "succeeded_ids": succeeded_ids, "failed_items": failed_items}


def batch_delete_documents(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    document_ids: list[int],
    knowledge_base_id: int | None = None,
    hard_delete: bool = False,
) -> dict[str, Any]:
    """批量删除文档：默认软删除进入回收站并立即停用切片索引；支持显式知识库范围校验防跨库误删。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    docs = list(
        db.scalars(
            select(KnowledgeDocument).where(
                KnowledgeDocument.project_id == project_id,
                KnowledgeDocument.id.in_(document_ids),
            )
        ).all()
    )
    if knowledge_base_id is not None and any(d.knowledge_base_id != knowledge_base_id for d in docs):
        raise AppError(400, "DOCUMENT_SCOPE_MISMATCH", "所选文档不属于当前知识库范围，请刷新列表后重试")
    found_ids = [d.id for d in docs]
    if not found_ids:
        return {"affected_documents": 0, "affected_chunks": 0, "hard_delete": hard_delete}

    if hard_delete:
        retire_summaries_for_documents(db, project_id, found_ids, reason="来源文档已物理删除")
        chunks_removed = purge_document_chunks(db, found_ids)
        for doc in docs:
            db.delete(doc)
    else:
        now = datetime.now(UTC)
        chunks_removed = deactivate_document_chunks(db, found_ids)
        for doc in docs:
            doc.deleted_at = now
            doc.index_status = "deleted"
            doc.updated_at = now
        retire_summaries_for_documents(db, project_id, found_ids, reason="来源文档已删除")

    kb_ids = {d.knowledge_base_id for d in docs}
    for kb_id in kb_ids:
        mark_aggregate_summaries_stale(
            db,
            project_id=project_id,
            knowledge_base_id=kb_id,
            reason="知识库文档已删除，成员清单发生变化",
        )

    record_audit(
        db,
        action="knowledge.doc.hard_delete" if hard_delete else "knowledge.doc.soft_delete",
        resource_type="knowledge_document",
        resource_id=",".join(str(i) for i in found_ids),
        summary=f"批量{'物理' if hard_delete else '软'}删除 {len(found_ids)} 篇知识文档",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    return {"affected_documents": len(found_ids), "affected_chunks": chunks_removed, "hard_delete": hard_delete}


def restore_documents(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    document_ids: list[int],
    knowledge_base_id: int | None = None,
) -> dict[str, Any]:
    """从回收站批量恢复文档，并同步恢复对应切片索引激活状态；支持显式知识库范围校验。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    docs = list(
        db.scalars(
            select(KnowledgeDocument).where(
                KnowledgeDocument.project_id == project_id,
                KnowledgeDocument.id.in_(document_ids),
                KnowledgeDocument.deleted_at.is_not(None),
            )
        ).all()
    )
    if knowledge_base_id is not None and any(d.knowledge_base_id != knowledge_base_id for d in docs):
        raise AppError(400, "DOCUMENT_SCOPE_MISMATCH", "所选文档不属于当前知识库范围，请刷新列表后重试")
    found_ids = [d.id for d in docs]
    if not found_ids:
        return {"restored_documents": 0, "reactivated_chunks": 0}

    now = datetime.now(UTC)
    for doc in docs:
        doc.deleted_at = None
        doc.index_status = "indexed" if doc.chunk_count > 0 else "pending"
        doc.updated_at = now
    reactivated = activate_document_chunks(db, found_ids)
    revalidate_restored_document_summaries(db, project_id, found_ids)
    for kb_id in {d.knowledge_base_id for d in docs}:
        mark_aggregate_summaries_stale(
            db,
            project_id=project_id,
            knowledge_base_id=kb_id,
            reason="知识库文档已从回收站恢复，成员清单发生变化",
        )

    record_audit(
        db,
        action="knowledge.doc.restore",
        resource_type="knowledge_document",
        resource_id=",".join(str(i) for i in found_ids),
        summary=f"从回收站恢复 {len(found_ids)} 篇知识文档",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    return {"restored_documents": len(found_ids), "reactivated_chunks": reactivated}
