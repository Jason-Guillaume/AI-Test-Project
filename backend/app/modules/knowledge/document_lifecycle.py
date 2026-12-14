"""知识文档入库与更新（列表查询、文本创建、文件上传、版本更新与索引调度）。"""
from __future__ import annotations

from datetime import UTC, datetime

from fastapi import BackgroundTasks
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.engine import execution_engine
from app.modules.execution.service import ExecutionService
from app.modules.knowledge import index_rebuild as _index_rebuild  # noqa: F401 确保注册 knowledge_index/knowledge_rebuild 处理器
from app.modules.knowledge.chunking import compute_content_hash
from app.modules.knowledge.indexing import (
    ASYNC_INDEX_CHAR_THRESHOLD,
    index_document_pipeline,
)
from app.modules.knowledge.kb_ops import get_doc_or_404, resolve_kb
from app.modules.knowledge.models import KnowledgeDocument, KnowledgeDocumentVersion
from app.modules.knowledge.parsers import detect_source_type, parse_document
from app.modules.knowledge.schemas import KnowledgeDocCreate, KnowledgeDocUpdate
from app.modules.knowledge.summaries.auto_scheduler import (
    record_auto_summary_intent,
    schedule_auto_summary_after_commit,
)
from app.modules.knowledge.summaries.engine import (
    mark_aggregate_summaries_stale,
    mark_document_summaries_stale,
)
from app.modules.system.service import record_audit


def list_documents(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    knowledge_base_id: int | None = None,
    category: str | None = None,
    source_type: str | None = None,
    index_status: str | None = None,
    include_deleted: bool = False,
) -> list[KnowledgeDocument]:
    """查询项目下的知识文档列表。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    stmt = select(KnowledgeDocument).where(KnowledgeDocument.project_id == project_id)
    if not include_deleted:
        stmt = stmt.where(KnowledgeDocument.deleted_at.is_(None))
    if knowledge_base_id is not None:
        stmt = stmt.where(KnowledgeDocument.knowledge_base_id == knowledge_base_id)
    if category:
        stmt = stmt.where(KnowledgeDocument.category == category)
    if source_type:
        stmt = stmt.where(KnowledgeDocument.source_type == source_type)
    if index_status:
        stmt = stmt.where(KnowledgeDocument.index_status == index_status)
    return list(db.scalars(stmt.order_by(KnowledgeDocument.id.desc())).all())


def schedule_or_run_index(
    db: Session,
    *,
    doc: KnowledgeDocument,
    org_id: int,
    user_id: int | None,
    raw_bytes: bytes | None = None,
    filename: str | None = None,
    reparse_from_artifact: bool = False,
    force_reembed: bool = False,
    async_index: bool = False,
    background_tasks: BackgroundTasks | None = None,
    trigger_event: str = "document_updated",
    source_or_scope_changed: bool = True,
) -> dict[str, object] | None:
    """按文档规模与参数决定同步执行索引或提交持久化统一 ExecutionEngine / RQ Job。

    同步路径返回索引结果字典（投影已提交）；异步路径返回 None（由 knowledge_index Worker 提交后触发自动摘要）。
    """
    should_async = async_index or (len(doc.content) >= ASYNC_INDEX_CHAR_THRESHOLD and background_tasks is not None)
    if should_async:
        job, _ = execution_engine.submit_job(
            db,
            org_id=org_id,
            project_id=doc.project_id,
            job_type="knowledge_index",
            user_id=user_id,
            payload={
                "document_id": doc.id,
                "version": doc.current_version,
                "reparse_from_artifact": reparse_from_artifact,
                "force_reembed": force_reembed,
                "async": True,
                "trigger_event": trigger_event,
                "source_or_scope_changed": source_or_scope_changed,
            },
            concurrency_key=f"kdoc-index:{doc.id}",
            is_idempotent=True,
            max_retries=2,
            timeout_seconds=600,
            lease_seconds=90,
            auto_dispatch=False,
        )
        doc.last_job_id = job.id
        doc.index_status = "pending"
        db.commit()
        execution_engine.dispatch_pending_jobs()
        if execution_engine.dispatch_mode == "local_worker":
            execution_engine.wait_idle(timeout=15.0)
        return None

    try:
        res = index_document_pipeline(
            db, doc=doc, org_id=org_id, user_id=user_id, raw_bytes=raw_bytes, filename=filename,
            reparse_from_artifact=reparse_from_artifact, force_reembed=force_reembed,
        )
        effective_changed = source_or_scope_changed or bool(res.get("projection_changed"))
        record_auto_summary_intent(
            db, doc=doc, projection_revision=str(res.get("projection_revision") or ""),
            trigger_event=trigger_event, source_or_scope_changed=effective_changed,
        )
        db.commit()
        return res
    except Exception:
        db.commit()
        raise


def _add_document_version(
    db: Session,
    *,
    doc: KnowledgeDocument,
    content_hash: str,
    content_snapshot: str,
    change_note: str,
    created_by: int | None,
    artifact_id: int | None = None,
) -> None:
    db.add(
        KnowledgeDocumentVersion(
            document_id=doc.id,
            project_id=doc.project_id,
            version_number=doc.current_version,
            content_hash=content_hash,
            content_snapshot=content_snapshot,
            artifact_id=artifact_id,
            change_note=change_note,
            index_status="pending",
            created_by=created_by,
        )
    )


def _post_sync_auto_summary(
    db: Session,
    *,
    doc: KnowledgeDocument,
    org_id: int,
    auth: AuthContext,
    trigger_event: str,
    idx_res: dict[str, object] | None,
    source_or_scope_changed: bool = True,
) -> None:
    if idx_res is None:
        return
    schedule_auto_summary_after_commit(
        db,
        doc=doc,
        org_id=org_id,
        user_id=auth.user_id,
        trigger_event=trigger_event,
        source_or_scope_changed=source_or_scope_changed or bool(idx_res.get("projection_changed")),
        projection_revision=str(idx_res.get("projection_revision") or ""),
        auth=auth,
    )


def create_document(
    db: Session,
    auth: AuthContext,
    project_id: int,
    body: KnowledgeDocCreate,
    *,
    background_tasks: BackgroundTasks | None = None,
) -> KnowledgeDocument:
    """创建文本/Markdown 知识文档并执行内容哈希去重与索引。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    kb = resolve_kb(db, project_id=project_id, kb_id=body.knowledge_base_id, user_id=auth.user_id)
    src_type = detect_source_type(filename=body.source_ref or None, explicit_type=body.source_type, raw_text=body.content)
    chash = compute_content_hash(body.content)

    duplicate = db.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.project_id == project_id,
            KnowledgeDocument.knowledge_base_id == kb.id,
            KnowledgeDocument.content_hash == chash,
            KnowledgeDocument.deleted_at.is_(None),
            KnowledgeDocument.index_status == "indexed",
        )
    )
    if duplicate is not None and duplicate.title == body.title.strip():
        return duplicate

    doc = KnowledgeDocument(
        project_id=project_id,
        knowledge_base_id=kb.id,
        title=body.title.strip(),
        category=body.category.strip() or kb.category,
        source_type=src_type,
        source_origin=body.source_origin,
        source_ref=body.source_ref,
        content=body.content,
        content_hash=chash,
        current_version=1,
        index_status="pending",
        metadata_json=body.metadata or {},
        chunk_count=0,
        created_by=auth.user_id,
    )
    db.add(doc)
    db.flush()
    _add_document_version(
        db, doc=doc, content_hash=chash, content_snapshot=body.content, change_note=body.change_note, created_by=auth.user_id
    )
    record_audit(
        db,
        action="knowledge.doc.create",
        resource_type="knowledge_document",
        resource_id=doc.id,
        summary=f"入库知识文档：{doc.title}（{src_type}）",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    idx_res = schedule_or_run_index(
        db, doc=doc, org_id=org_id, user_id=auth.user_id, async_index=body.async_index,
        background_tasks=background_tasks, trigger_event="document_created", source_or_scope_changed=True,
    )
    db.refresh(doc)
    _post_sync_auto_summary(db, doc=doc, org_id=org_id, auth=auth, trigger_event="document_created", idx_res=idx_res)
    return doc


def upload_document(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    filename: str,
    file_bytes: bytes,
    content_type: str = "application/octet-stream",
    title: str | None = None,
    knowledge_base_id: int | None = None,
    category: str = "general",
    source_type: str | None = None,
    async_index: bool = False,
    background_tasks: BackgroundTasks | None = None,
) -> KnowledgeDocument:
    """上传二进制/文本业务文件（PDF/DOCX/MD/TXT/XLSX/CSV/JSON/OpenAPI），原文件存统一 Artifact。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    if not file_bytes:
        raise AppError(400, "EMPTY_FILE", "上传文件不能为空")

    kb = resolve_kb(db, project_id=project_id, kb_id=knowledge_base_id, user_id=auth.user_id)
    art = ExecutionService.save_artifact(
        db, project_id=project_id, kind="knowledge_source", filename=filename, content=file_bytes, content_type=content_type
    )
    resolved_type = detect_source_type(filename=filename, explicit_type=source_type)
    parsed = parse_document(raw_bytes=file_bytes, filename=filename, source_type=resolved_type)
    chash = compute_content_hash(parsed.plain_text or art.sha256)

    doc = KnowledgeDocument(
        project_id=project_id,
        knowledge_base_id=kb.id,
        title=(title or filename).strip()[:200],
        category=category or kb.category,
        source_type=parsed.source_type,
        source_origin="upload",
        source_ref=filename[:255],
        artifact_id=art.id,
        content=parsed.plain_text,
        content_hash=chash,
        current_version=1,
        index_status="pending",
        metadata_json={"filename": filename, "size_bytes": len(file_bytes), **parsed.metadata},
        chunk_count=0,
        created_by=auth.user_id,
    )
    db.add(doc)
    db.flush()
    _add_document_version(
        db,
        doc=doc,
        content_hash=chash,
        content_snapshot=parsed.plain_text,
        change_note=f"上传文件 {filename}",
        created_by=auth.user_id,
        artifact_id=art.id,
    )
    record_audit(
        db,
        action="knowledge.doc.upload",
        resource_type="knowledge_document",
        resource_id=doc.id,
        summary=f"上传知识文档：{doc.title}（{parsed.source_type}, {len(file_bytes)}B）",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    idx_res = schedule_or_run_index(
        db, doc=doc, org_id=org_id, user_id=auth.user_id, raw_bytes=file_bytes, filename=filename,
        reparse_from_artifact=async_index, async_index=async_index, background_tasks=background_tasks,
        trigger_event="document_uploaded", source_or_scope_changed=True,
    )
    db.refresh(doc)
    _post_sync_auto_summary(db, doc=doc, org_id=org_id, auth=auth, trigger_event="document_uploaded", idx_res=idx_res)
    return doc


def update_document(
    db: Session,
    auth: AuthContext,
    project_id: int,
    document_id: int,
    body: KnowledgeDocUpdate,
    *,
    background_tasks: BackgroundTasks | None = None,
) -> KnowledgeDocument:
    """更新文档元数据或内容；内容变更时自动生成新版本并执行增量索引。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    doc = get_doc_or_404(db, project_id=project_id, document_id=document_id)

    content_changed = False
    category_changed = False
    if body.title is not None:
        doc.title = body.title.strip()
    if body.category is not None:
        new_category = body.category.strip()
        if new_category != doc.category:
            category_changed = True
        doc.category = new_category
    if body.source_type is not None:
        doc.source_type = detect_source_type(explicit_type=body.source_type)
    if body.source_ref is not None:
        doc.source_ref = body.source_ref
    if body.metadata is not None:
        doc.metadata_json = body.metadata

    if body.content is not None:
        new_hash = compute_content_hash(body.content)
        if new_hash != doc.content_hash:
            content_changed = True
            doc.content = body.content
            doc.content_hash = new_hash
            doc.current_version += 1
            _add_document_version(
                db,
                doc=doc,
                content_hash=new_hash,
                content_snapshot=body.content,
                change_note=body.change_note,
                created_by=auth.user_id,
            )
    doc.updated_at = datetime.now(UTC)
    db.flush()
    if content_changed or category_changed:
        reason = f"文档内容更新至 v{doc.current_version}" if content_changed else f"文档分类变更至 {doc.category}"
        mark_document_summaries_stale(db, project_id=project_id, document_id=doc.id, reason=reason)
        mark_aggregate_summaries_stale(
            db, project_id=project_id, knowledge_base_id=doc.knowledge_base_id, reason=f"文档「{doc.title}」{reason}"
        )

    idx_res: dict[str, object] | None = None
    if content_changed or body.title is not None or body.category is not None or body.metadata is not None:
        idx_res = schedule_or_run_index(
            db, doc=doc, org_id=org_id, user_id=auth.user_id, async_index=body.async_index,
            background_tasks=background_tasks, trigger_event="document_updated",
            source_or_scope_changed=content_changed or category_changed,
        )
    else:
        db.commit()
    db.refresh(doc)
    _post_sync_auto_summary(
        db, doc=doc, org_id=org_id, auth=auth, trigger_event="document_updated",
        idx_res=idx_res, source_or_scope_changed=content_changed or category_changed,
    )
    return doc
