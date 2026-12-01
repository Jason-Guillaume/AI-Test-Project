"""知识库与文档全生命周期管理（项目级知识库、上传/版本/重解析/重索引/失败重试/回收站/业务资产授权同步）。

架构红线：
- 同步项目业务资产时，一律通过各模块公开 Service 接口获取数据，禁止跨模块直接查询其他模块的敏感 ORM 表；
- 所有敏感与跨项目访问均由后端强制校验权限，越权统一返回 404 隐藏资源存在性。
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import BackgroundTasks
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.api_testing.service import ApiTestingService
from app.modules.defects.defect_service import DefectService
from app.modules.execution.service import ExecutionService
from app.modules.knowledge.chunking import compute_content_hash
from app.modules.knowledge.embedding import resolve_embedding_model_config
from app.modules.knowledge.indexing import (
    ASYNC_INDEX_CHAR_THRESHOLD,
    activate_document_chunks,
    deactivate_document_chunks,
    index_document_pipeline,
    purge_document_chunks,
    run_background_index_job,
)
from app.modules.knowledge.models import (
    KnowledgeBase,
    KnowledgeDocument,
    KnowledgeDocumentVersion,
)
from app.modules.knowledge.parsers import detect_source_type, parse_document
from app.modules.knowledge.reranking import resolve_rerank_model_config
from app.modules.knowledge.schemas import (
    BUSINESS_ASSET_TYPES,
    BusinessAssetSyncOut,
    BusinessAssetSyncRequest,
    KnowledgeBaseCreate,
    KnowledgeBaseUpdate,
    KnowledgeDocCreate,
    KnowledgeDocUpdate,
)
from app.modules.projects.service import ProjectService
from app.modules.system.service import record_audit
from app.modules.test_management.service import TestManagementService


def _get_or_create_default_kb(db: Session, *, project_id: int, user_id: int | None) -> KnowledgeBase:
    kb = db.scalar(
        select(KnowledgeBase)
        .where(KnowledgeBase.project_id == project_id, KnowledgeBase.deleted_at.is_(None))
        .order_by(KnowledgeBase.is_default.desc(), KnowledgeBase.id.asc())
        .limit(1)
    )
    if kb is not None:
        return kb
    kb = KnowledgeBase(
        project_id=project_id,
        name="默认项目知识库",
        category="general",
        description="项目自动初始化的默认知识库",
        is_default=True,
        created_by=user_id,
    )
    db.add(kb)
    db.flush()
    return kb


def _resolve_kb(db: Session, *, project_id: int, kb_id: int | None, user_id: int | None) -> KnowledgeBase:
    if kb_id is None:
        return _get_or_create_default_kb(db, project_id=project_id, user_id=user_id)
    kb = db.scalar(
        select(KnowledgeBase).where(
            KnowledgeBase.id == kb_id,
            KnowledgeBase.project_id == project_id,
            KnowledgeBase.deleted_at.is_(None),
        )
    )
    if kb is None:
        raise AppError(404, "KNOWLEDGE_BASE_NOT_FOUND", "知识库不存在")
    return kb


def _get_doc_or_404(db: Session, *, project_id: int, document_id: int, include_deleted: bool = False) -> KnowledgeDocument:
    stmt = select(KnowledgeDocument).where(
        KnowledgeDocument.id == document_id,
        KnowledgeDocument.project_id == project_id,
    )
    if not include_deleted:
        stmt = stmt.where(KnowledgeDocument.deleted_at.is_(None))
    doc = db.scalar(stmt)
    if doc is None:
        raise AppError(404, "KNOWLEDGE_DOCUMENT_NOT_FOUND", "知识文档不存在")
    return doc


# ─── 项目级知识库管理 ──────────────────────────────────────────────────────────


def list_knowledge_bases(db: Session, auth: AuthContext, project_id: int, *, category: str | None = None) -> list[KnowledgeBase]:
    require_project_role(db, auth, project_id, min_role="viewer")
    stmt = select(KnowledgeBase).where(KnowledgeBase.project_id == project_id, KnowledgeBase.deleted_at.is_(None))
    if category:
        stmt = stmt.where(KnowledgeBase.category == category)
    return list(db.scalars(stmt.order_by(KnowledgeBase.is_default.desc(), KnowledgeBase.id.desc())).all())


def create_knowledge_base(
    db: Session, auth: AuthContext, project_id: int, body: KnowledgeBaseCreate
) -> KnowledgeBase:
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    # 校验绑定的模型配置属于当前组织
    if body.embedding_model_id is not None:
        resolve_embedding_model_config(db, organization_id=org_id, model_config_id=body.embedding_model_id)
    if body.rerank_model_id is not None:
        resolve_rerank_model_config(db, organization_id=org_id, model_config_id=body.rerank_model_id)

    invalid_assets = [a for a in body.authorized_asset_types if a not in BUSINESS_ASSET_TYPES]
    if invalid_assets:
        raise AppError(400, "INVALID_ASSET_TYPE", f"不支持的业务资产类型：{', '.join(invalid_assets)}")

    kb = KnowledgeBase(
        project_id=project_id,
        name=body.name.strip(),
        category=body.category.strip() or "general",
        description=body.description.strip(),
        embedding_model_id=body.embedding_model_id,
        rerank_model_id=body.rerank_model_id,
        retrieval_config_json=body.retrieval_config.model_dump(),
        authorized_asset_types=list(dict.fromkeys(body.authorized_asset_types)),
        is_default=body.is_default,
        created_by=auth.user_id,
    )
    db.add(kb)
    db.flush()
    record_audit(
        db,
        action="knowledge.kb.create",
        resource_type="knowledge_base",
        resource_id=kb.id,
        summary=f"创建项目知识库：{kb.name} ({kb.category})",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    db.refresh(kb)
    return kb


def update_knowledge_base(
    db: Session, auth: AuthContext, project_id: int, kb_id: int, body: KnowledgeBaseUpdate
) -> KnowledgeBase:
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    kb = _resolve_kb(db, project_id=project_id, kb_id=kb_id, user_id=auth.user_id)
    patch = body.model_dump(exclude_unset=True)
    if "embedding_model_id" in patch and patch["embedding_model_id"] is not None:
        resolve_embedding_model_config(db, organization_id=org_id, model_config_id=patch["embedding_model_id"])
    if "rerank_model_id" in patch and patch["rerank_model_id"] is not None:
        resolve_rerank_model_config(db, organization_id=org_id, model_config_id=patch["rerank_model_id"])
    if "authorized_asset_types" in patch and patch["authorized_asset_types"] is not None:
        invalid_assets = [a for a in patch["authorized_asset_types"] if a not in BUSINESS_ASSET_TYPES]
        if invalid_assets:
            raise AppError(400, "INVALID_ASSET_TYPE", f"不支持的业务资产类型：{', '.join(invalid_assets)}")
        kb.authorized_asset_types = list(dict.fromkeys(patch["authorized_asset_types"]))
        patch.pop("authorized_asset_types")
    if "retrieval_config" in patch:
        rc = patch.pop("retrieval_config")
        if rc is not None:
            kb.retrieval_config_json = rc
    for k, v in patch.items():
        setattr(kb, k, v)
    kb.updated_at = datetime.now(UTC)
    db.commit()
    db.refresh(kb)
    return kb


# ─── 文档创建、上传、更新、版本管理与回收站 ──────────────────────────────────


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


def _schedule_or_run_index(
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
) -> None:
    should_async = async_index or (len(doc.content) >= ASYNC_INDEX_CHAR_THRESHOLD and background_tasks is not None)
    if should_async and background_tasks is not None:
        job = ExecutionService.create_job(
            db,
            org_id=org_id,
            project_id=doc.project_id,
            job_type="knowledge_index",
            user_id=user_id,
            payload={"document_id": doc.id, "version": doc.current_version, "async": True},
            is_idempotent=True,
            max_retries=2,
        )
        doc.last_job_id = job.id
        doc.index_status = "pending"
        db.commit()
        background_tasks.add_task(
            run_background_index_job,
            document_id=doc.id,
            org_id=org_id,
            user_id=user_id,
            job_id=job.id,
            reparse_from_artifact=reparse_from_artifact,
            force_reembed=force_reembed,
        )
        return

    try:
        index_document_pipeline(
            db,
            doc=doc,
            org_id=org_id,
            user_id=user_id,
            raw_bytes=raw_bytes,
            filename=filename,
            reparse_from_artifact=reparse_from_artifact,
            force_reembed=force_reembed,
        )
        db.commit()
    except Exception:
        # 持久化失败状态（doc.index_status='failed' 与 job.status='failed'），再将真实错误抛给调用方
        db.commit()
        raise


def create_document(
    db: Session,
    auth: AuthContext,
    project_id: int,
    body: KnowledgeDocCreate,
    *,
    background_tasks: BackgroundTasks | None = None,
) -> KnowledgeDocument:
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    kb = _resolve_kb(db, project_id=project_id, kb_id=body.knowledge_base_id, user_id=auth.user_id)
    src_type = detect_source_type(filename=body.source_ref or None, explicit_type=body.source_type, raw_text=body.content)
    chash = compute_content_hash(body.content)

    # 内容哈希去重：同知识库下若存在完全相同内容哈希的未删除文档，直接返回已有文档避免重复索引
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
    db.add(
        KnowledgeDocumentVersion(
            document_id=doc.id,
            project_id=project_id,
            version_number=1,
            content_hash=chash,
            content_snapshot=body.content,
            change_note=body.change_note,
            index_status="pending",
            created_by=auth.user_id,
        )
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
    _schedule_or_run_index(
        db,
        doc=doc,
        org_id=org_id,
        user_id=auth.user_id,
        async_index=body.async_index,
        background_tasks=background_tasks,
    )
    db.refresh(doc)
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

    kb = _resolve_kb(db, project_id=project_id, kb_id=knowledge_base_id, user_id=auth.user_id)
    art = ExecutionService.save_artifact(
        db,
        project_id=project_id,
        kind="knowledge_source",
        filename=filename,
        content=file_bytes,
        content_type=content_type,
    )
    resolved_type = detect_source_type(filename=filename, explicit_type=source_type)
    # 先快速解析一次得到正文与哈希用于版本与去重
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
    db.add(
        KnowledgeDocumentVersion(
            document_id=doc.id,
            project_id=project_id,
            version_number=1,
            content_hash=chash,
            content_snapshot=parsed.plain_text,
            artifact_id=art.id,
            change_note=f"上传文件 {filename}",
            index_status="pending",
            created_by=auth.user_id,
        )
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
    _schedule_or_run_index(
        db,
        doc=doc,
        org_id=org_id,
        user_id=auth.user_id,
        raw_bytes=file_bytes,
        filename=filename,
        reparse_from_artifact=async_index,
        async_index=async_index,
        background_tasks=background_tasks,
    )
    db.refresh(doc)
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
    doc = _get_doc_or_404(db, project_id=project_id, document_id=document_id)

    content_changed = False
    if body.title is not None:
        doc.title = body.title.strip()
    if body.category is not None:
        doc.category = body.category.strip()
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
            db.add(
                KnowledgeDocumentVersion(
                    document_id=doc.id,
                    project_id=project_id,
                    version_number=doc.current_version,
                    content_hash=new_hash,
                    content_snapshot=body.content,
                    change_note=body.change_note,
                    index_status="pending",
                    created_by=auth.user_id,
                )
            )
    doc.updated_at = datetime.now(UTC)
    db.flush()

    if content_changed or body.title is not None or body.category is not None or body.metadata is not None:
        _schedule_or_run_index(
            db,
            doc=doc,
            org_id=org_id,
            user_id=auth.user_id,
            async_index=body.async_index,
            background_tasks=background_tasks,
        )
    else:
        db.commit()
    db.refresh(doc)
    return doc


def list_document_versions(
    db: Session, auth: AuthContext, project_id: int, document_id: int
) -> list[KnowledgeDocumentVersion]:
    require_project_role(db, auth, project_id, min_role="viewer")
    _get_doc_or_404(db, project_id=project_id, document_id=document_id, include_deleted=True)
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
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    doc = _get_doc_or_404(db, project_id=project_id, document_id=document_id)
    _schedule_or_run_index(
        db,
        doc=doc,
        org_id=org_id,
        user_id=auth.user_id,
        reparse_from_artifact=reparse_from_artifact,
        force_reembed=force_reembed,
        async_index=async_index,
        background_tasks=background_tasks,
    )
    db.refresh(doc)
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
            index_document_pipeline(db, doc=doc, org_id=org_id, user_id=auth.user_id, force_reembed=True)
            db.commit()
            succeeded_ids.append(doc.id)
        except Exception as exc:  # noqa: BLE001
            db.commit()
            failed_items.append({"document_id": doc.id, "error": getattr(exc, "message", str(exc))})
    return {
        "total_retried": len(docs),
        "succeeded_ids": succeeded_ids,
        "failed_items": failed_items,
    }


def batch_delete_documents(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    document_ids: list[int],
    hard_delete: bool = False,
) -> dict[str, Any]:
    """批量删除文档：默认软删除进入回收站并立即停用切片索引；支持物理硬删除。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    docs = list(
        db.scalars(
            select(KnowledgeDocument).where(
                KnowledgeDocument.project_id == project_id,
                KnowledgeDocument.id.in_(document_ids),
            )
        ).all()
    )
    found_ids = [d.id for d in docs]
    if not found_ids:
        return {"affected_documents": 0, "affected_chunks": 0, "hard_delete": hard_delete}

    if hard_delete:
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
) -> dict[str, Any]:
    """从回收站批量恢复文档，并同步恢复对应切片索引激活状态。"""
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
    found_ids = [d.id for d in docs]
    if not found_ids:
        return {"restored_documents": 0, "reactivated_chunks": 0}

    now = datetime.now(UTC)
    for doc in docs:
        doc.deleted_at = None
        doc.index_status = "indexed" if doc.chunk_count > 0 else "pending"
        doc.updated_at = now
    reactivated = activate_document_chunks(db, found_ids)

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


# ─── 项目业务知识授权同步（仅通过各模块公开 Service 接口） ──────────────────


def _collect_authorized_business_items(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    asset_type: str,
    limit: int,
) -> list[dict[str, Any]]:
    """通过各业务模块公开服务接口拉取可索引文本，禁止跨模块直接查表。"""
    items: list[dict[str, Any]] = []
    if asset_type == "api_definition":
        page = ApiTestingService.list_definitions(db, auth, project_id, page=1, page_size=limit)
        for api in page.items:
            content = (
                f"# 接口：{api.name}\n\n"
                f"- 方法与路径：`{api.method} {api.path}`\n"
                f"- 请求体类型：{api.body_type}\n"
                f"- 描述：{api.description or '无'}\n"
            )
            items.append(
                {
                    "title": f"[接口文档] {api.method} {api.path} - {api.name}",
                    "category": "api_doc",
                    "source_ref": f"api_definition:{api.id}",
                    "content": content,
                    "metadata": {"asset_type": "api_definition", "asset_id": api.id, "method": api.method, "path": api.path},
                }
            )
    elif asset_type == "test_case":
        page = TestManagementService.list_cases(db, auth, project_id, page=1, page_size=limit)
        for tc in page.items:
            content = (
                f"# 测试用例：{tc.title}\n\n"
                f"- 类型：{tc.case_type} | 优先级：{tc.priority} | 评审状态：{tc.review_status}\n"
                f"- 前置条件：{tc.preconditions or '无'}\n"
                f"- 预期结果：{tc.expected_result or '无'}\n"
            )
            items.append(
                {
                    "title": f"[测试用例] {tc.title}",
                    "category": "test_case",
                    "source_ref": f"test_case:{tc.id}",
                    "content": content,
                    "metadata": {"asset_type": "test_case", "asset_id": tc.id, "case_type": tc.case_type, "priority": tc.priority},
                }
            )
    elif asset_type == "test_suite":
        suites = TestManagementService.list_suites(db, auth, project_id)[:limit]
        for s in suites:
            items.append(
                {
                    "title": f"[测试套件] {s.name}",
                    "category": "test_case",
                    "source_ref": f"test_suite:{s.id}",
                    "content": f"# 测试套件：{s.name}\n\n说明：{s.description or '无'}",
                    "metadata": {"asset_type": "test_suite", "asset_id": s.id},
                }
            )
    elif asset_type == "business_scenario":
        scenarios = TestManagementService.list_scenarios(db, auth, project_id)[:limit]
        for sc in scenarios:
            steps_desc = "\n".join(f"- 步骤 {idx + 1}: {st}" for idx, st in enumerate(sc.steps or []))
            items.append(
                {
                    "title": f"[业务流程] {sc.name}",
                    "category": "business_flow",
                    "source_ref": f"business_scenario:{sc.id}",
                    "content": f"# 业务流程：{sc.name}\n\n说明：{sc.description or '无'}\n\n## 流程步骤\n{steps_desc}",
                    "metadata": {"asset_type": "business_scenario", "asset_id": sc.id},
                }
            )
    elif asset_type == "defect":
        page = DefectService.list_defects(db, auth, project_id, page=1, page_size=limit)
        for bug in page.items:
            content = (
                f"# 历史缺陷：{bug.defect_key} {bug.title}\n\n"
                f"- 严重程度：{bug.severity} | 优先级：{bug.priority} | 状态：{bug.status}\n"
                f"- 复现步骤：{bug.reproduction_steps or '无'}\n"
            )
            items.append(
                {
                    "title": f"[历史缺陷] {bug.defect_key} {bug.title}",
                    "category": "defect",
                    "source_ref": f"defect:{bug.id}",
                    "content": content,
                    "metadata": {"asset_type": "defect", "asset_id": bug.id, "defect_key": bug.defect_key, "severity": bug.severity},
                }
            )
    elif asset_type == "project_overview":
        proj = ProjectService.get_project(db, auth, project_id)
        items.append(
            {
                "title": f"[项目业务说明] {proj.name} ({proj.key})",
                "category": "business_doc",
                "source_ref": f"project_overview:{proj.id}",
                "content": f"# 项目概述：{proj.name}\n\n标识：{proj.key}\n\n描述：{proj.description or '无'}",
                "metadata": {"asset_type": "project_overview", "asset_id": proj.id},
            }
        )
    return items


def sync_business_assets(
    db: Session, auth: AuthContext, project_id: int, body: BusinessAssetSyncRequest
) -> BusinessAssetSyncOut:
    """将经明确授权的项目业务资产通过模块公开接口同步并增量索引到知识库。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    if not body.authorized:
        raise AppError(403, "BUSINESS_ASSET_NOT_AUTHORIZED", "必须显式确认 authorized=true 才允许同步项目业务资产")

    invalid = [a for a in body.asset_types if a not in BUSINESS_ASSET_TYPES]
    if invalid:
        raise AppError(400, "INVALID_ASSET_TYPE", f"不支持的业务资产类型：{', '.join(invalid)}")

    kb = _resolve_kb(db, project_id=project_id, kb_id=body.knowledge_base_id, user_id=auth.user_id)
    # 校验资产类型是否在知识库授权白名单内
    allowed_set = set(kb.authorized_asset_types or [])
    unauthorized = [a for a in body.asset_types if a not in allowed_set]
    if unauthorized:
        raise AppError(
            403,
            "ASSET_TYPE_NOT_WHITELISTED",
            f"知识库 [{kb.name}] 未授权同步以下业务资产类型：{', '.join(unauthorized)}，请先在知识库配置中授权",
        )

    job = ExecutionService.create_job(
        db,
        org_id=org_id,
        project_id=project_id,
        job_type="knowledge_business_sync",
        user_id=auth.user_id,
        payload={"knowledge_base_id": kb.id, "asset_types": body.asset_types},
        is_idempotent=True,
        max_retries=1,
    )

    synced_ids: list[int] = []
    skipped_unchanged = 0
    try:
        for asset_type in body.asset_types:
            raw_items = _collect_authorized_business_items(
                db, auth, project_id, asset_type=asset_type, limit=body.limit_per_type
            )
            for item in raw_items:
                chash = compute_content_hash(item["content"])
                existing = db.scalar(
                    select(KnowledgeDocument).where(
                        KnowledgeDocument.project_id == project_id,
                        KnowledgeDocument.knowledge_base_id == kb.id,
                        KnowledgeDocument.source_ref == item["source_ref"],
                        KnowledgeDocument.deleted_at.is_(None),
                    )
                )
                if existing is not None:
                    if existing.content_hash == chash and existing.index_status == "indexed":
                        skipped_unchanged += 1
                        continue
                    existing.title = item["title"][:200]
                    existing.content = item["content"]
                    existing.content_hash = chash
                    existing.current_version += 1
                    existing.metadata_json = item["metadata"]
                    db.add(
                        KnowledgeDocumentVersion(
                            document_id=existing.id,
                            project_id=project_id,
                            version_number=existing.current_version,
                            content_hash=chash,
                            content_snapshot=item["content"],
                            change_note="业务资产增量同步",
                            index_status="pending",
                            created_by=auth.user_id,
                        )
                    )
                    index_document_pipeline(db, doc=existing, org_id=org_id, user_id=auth.user_id, job_id=job.id)
                    synced_ids.append(existing.id)
                else:
                    doc = KnowledgeDocument(
                        project_id=project_id,
                        knowledge_base_id=kb.id,
                        title=item["title"][:200],
                        category=item["category"],
                        source_type="business_asset",
                        source_origin="business_sync",
                        source_ref=item["source_ref"],
                        content=item["content"],
                        content_hash=chash,
                        current_version=1,
                        index_status="pending",
                        metadata_json=item["metadata"],
                        created_by=auth.user_id,
                    )
                    db.add(doc)
                    db.flush()
                    db.add(
                        KnowledgeDocumentVersion(
                            document_id=doc.id,
                            project_id=project_id,
                            version_number=1,
                            content_hash=chash,
                            content_snapshot=item["content"],
                            change_note="业务资产首次授权同步",
                            index_status="pending",
                            created_by=auth.user_id,
                        )
                    )
                    index_document_pipeline(db, doc=doc, org_id=org_id, user_id=auth.user_id, job_id=job.id)
                    synced_ids.append(doc.id)

        ExecutionService.finish_job(db, job, status="succeeded")
        record_audit(
            db,
            action="knowledge.business_sync",
            resource_type="knowledge_base",
            resource_id=kb.id,
            summary=f"授权同步业务资产（{','.join(body.asset_types)}）：新增/更新 {len(synced_ids)} 篇，跳过未变 {skipped_unchanged} 篇",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
    except Exception as exc:  # noqa: BLE001
        ExecutionService.finish_job(db, job, status="failed", error_message=str(exc)[:1000])
        db.commit()
        raise

    return BusinessAssetSyncOut(
        knowledge_base_id=kb.id,
        synced_count=len(synced_ids),
        skipped_unchanged=skipped_unchanged,
        asset_types=list(body.asset_types),
        document_ids=synced_ids,
        job_id=job.id,
    )
