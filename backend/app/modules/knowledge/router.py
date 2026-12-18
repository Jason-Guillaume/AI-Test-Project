"""知识库管理与混合检索 REST API 路由。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, UploadFile, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.knowledge.integrations.router import router as integrations_router
from app.modules.knowledge.reader.router import router as reader_router
from app.modules.knowledge.schemas import (
    AgentKnowledgeSearchResponse,
    BatchDocumentIdsRequest,
    BusinessAssetSyncOut,
    BusinessAssetSyncRequest,
    ChunkPreviewRequest,
    ChunkPreviewResponse,
    KnowledgeBaseCreate,
    KnowledgeBaseHealthOut,
    KnowledgeBaseOut,
    KnowledgeBaseUpdate,
    KnowledgeChunkOut,
    KnowledgeDocCreate,
    KnowledgeDocOut,
    KnowledgeDocUpdate,
    KnowledgeDocVersionOut,
    KnowledgeModelOptionOut,
    KnowledgeSearchRequest,
    RebuildPreviewOut,
    RebuildRequest,
    RebuildStartOut,
)
from app.modules.knowledge.service import KnowledgeService
from app.modules.knowledge.summaries.router import router as summaries_router

router = APIRouter(tags=["knowledge"])
router.include_router(reader_router)
router.include_router(summaries_router)
router.include_router(integrations_router)

# ─── 项目级知识库 ──────────────────────────────────────────────────────────────
@router.get("/projects/{project_id}/knowledge/bases", response_model=list[KnowledgeBaseOut])
def list_knowledge_bases(
    project_id: int,
    category: str | None = Query(None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[KnowledgeBaseOut]:
    rows = KnowledgeService.list_knowledge_bases(db, auth, project_id, category=category)
    return [KnowledgeBaseOut.model_validate(r) for r in rows]


@router.post(
    "/projects/{project_id}/knowledge/bases",
    response_model=KnowledgeBaseOut,
    status_code=status.HTTP_201_CREATED,
)
def create_knowledge_base(
    project_id: int,
    body: KnowledgeBaseCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> KnowledgeBaseOut:
    return KnowledgeBaseOut.model_validate(KnowledgeService.create_knowledge_base(db, auth, project_id, body))


@router.patch("/projects/{project_id}/knowledge/bases/{kb_id}", response_model=KnowledgeBaseOut)
def update_knowledge_base(
    project_id: int,
    kb_id: int,
    body: KnowledgeBaseUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> KnowledgeBaseOut:
    return KnowledgeBaseOut.model_validate(KnowledgeService.update_knowledge_base(db, auth, project_id, kb_id, body))


@router.get("/projects/{project_id}/knowledge/models", response_model=list[KnowledgeModelOptionOut])
def list_knowledge_models(
    project_id: int,
    model_kind: str | None = Query(None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[KnowledgeModelOptionOut]:
    return KnowledgeService.list_project_knowledge_models(db, auth, project_id, model_kind=model_kind)


@router.post("/projects/{project_id}/knowledge/models/{model_id}/test")
def test_knowledge_model(
    project_id: int,
    model_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return KnowledgeService.test_project_knowledge_model(db, auth, project_id, model_id)


@router.get("/projects/{project_id}/knowledge/bases/{kb_id}/health", response_model=KnowledgeBaseHealthOut)
def get_knowledge_base_health(
    project_id: int,
    kb_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> KnowledgeBaseHealthOut:
    return KnowledgeService.get_kb_health(db, auth, project_id, kb_id)


@router.post("/projects/{project_id}/knowledge/bases/{kb_id}/chunk-preview", response_model=ChunkPreviewResponse)
def preview_chunking(
    project_id: int,
    kb_id: int,
    body: ChunkPreviewRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ChunkPreviewResponse:
    return KnowledgeService.preview_kb_chunking(db, auth, project_id, kb_id, body)


@router.get("/projects/{project_id}/knowledge/bases/{kb_id}/rebuild-preview", response_model=RebuildPreviewOut)
def preview_rebuild(
    project_id: int,
    kb_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> RebuildPreviewOut:
    return KnowledgeService.preview_kb_rebuild(db, auth, project_id, kb_id)


@router.post("/projects/{project_id}/knowledge/bases/{kb_id}/rebuild", response_model=RebuildStartOut)
def start_rebuild(
    project_id: int,
    kb_id: int,
    body: RebuildRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> RebuildStartOut:
    return KnowledgeService.start_kb_rebuild(db, auth, project_id, kb_id, body)


@router.get(
    "/projects/{project_id}/knowledge/documents/{document_id}/chunks",
    response_model=list[KnowledgeChunkOut],
)
def list_document_chunks(
    project_id: int,
    document_id: int,
    include_inactive: bool = Query(False),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[KnowledgeChunkOut]:
    rows = KnowledgeService.list_document_chunks(
        db, auth, project_id, document_id, include_inactive=include_inactive
    )
    return [KnowledgeChunkOut.model_validate(c) for c in rows]


# ─── 知识文档生命周期管理 ──────────────────────────────────────────────────────


@router.get("/projects/{project_id}/knowledge/documents", response_model=list[KnowledgeDocOut])
def list_documents(
    project_id: int,
    knowledge_base_id: int | None = Query(None),
    category: str | None = Query(None),
    source_type: str | None = Query(None),
    index_status: str | None = Query(None),
    include_deleted: bool = Query(False),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[KnowledgeDocOut]:
    rows = KnowledgeService.list_documents(
        db,
        auth,
        project_id,
        knowledge_base_id=knowledge_base_id,
        category=category,
        source_type=source_type,
        index_status=index_status,
        include_deleted=include_deleted,
    )
    return [KnowledgeDocOut.model_validate(d) for d in rows]


@router.post(
    "/projects/{project_id}/knowledge/documents",
    response_model=KnowledgeDocOut,
    status_code=status.HTTP_201_CREATED,
)
def create_document(
    project_id: int,
    body: KnowledgeDocCreate,
    background_tasks: BackgroundTasks,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> KnowledgeDocOut:
    doc = KnowledgeService.create_document(
        db,
        auth,
        project_id,
        title=body.title,
        content=body.content,
        source_type=body.source_type,
        metadata=body.metadata,
        category=body.category,
        source_origin=body.source_origin,
        source_ref=body.source_ref,
        knowledge_base_id=body.knowledge_base_id,
        change_note=body.change_note,
        async_index=body.async_index,
        background_tasks=background_tasks,
    )
    return KnowledgeDocOut.model_validate(doc)


@router.post(
    "/projects/{project_id}/knowledge/documents/upload",
    response_model=KnowledgeDocOut,
    status_code=status.HTTP_201_CREATED,
)
async def upload_document(
    project_id: int,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    title: str | None = Form(None),
    knowledge_base_id: int | None = Form(None),
    category: str = Form("general"),
    source_type: str | None = Form(None),
    async_index: bool = Form(False),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> KnowledgeDocOut:
    raw_bytes = await file.read()
    doc = KnowledgeService.upload_document(
        db,
        auth,
        project_id,
        filename=file.filename or "upload.txt",
        file_bytes=raw_bytes,
        content_type=file.content_type or "application/octet-stream",
        title=title,
        knowledge_base_id=knowledge_base_id,
        category=category,
        source_type=source_type,
        async_index=async_index,
        background_tasks=background_tasks,
    )
    return KnowledgeDocOut.model_validate(doc)


@router.patch("/projects/{project_id}/knowledge/documents/{document_id}", response_model=KnowledgeDocOut)
def update_document(
    project_id: int,
    document_id: int,
    body: KnowledgeDocUpdate,
    background_tasks: BackgroundTasks,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> KnowledgeDocOut:
    doc = KnowledgeService.update_document(
        db, auth, project_id, document_id, body, background_tasks=background_tasks
    )
    return KnowledgeDocOut.model_validate(doc)


@router.get(
    "/projects/{project_id}/knowledge/documents/{document_id}/versions",
    response_model=list[KnowledgeDocVersionOut],
)
def list_document_versions(
    project_id: int,
    document_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[KnowledgeDocVersionOut]:
    rows = KnowledgeService.list_document_versions(db, auth, project_id, document_id)
    return [KnowledgeDocVersionOut.model_validate(v) for v in rows]


@router.post("/projects/{project_id}/knowledge/documents/{document_id}/reparse", response_model=KnowledgeDocOut)
def reparse_document(
    project_id: int,
    document_id: int,
    background_tasks: BackgroundTasks,
    async_index: bool = Query(False),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> KnowledgeDocOut:
    doc = KnowledgeService.reparse_document(
        db, auth, project_id, document_id, async_index=async_index, background_tasks=background_tasks
    )
    return KnowledgeDocOut.model_validate(doc)


@router.post("/projects/{project_id}/knowledge/documents/{document_id}/reindex", response_model=KnowledgeDocOut)
def reindex_document(
    project_id: int,
    document_id: int,
    background_tasks: BackgroundTasks,
    force_reembed: bool = Query(True),
    async_index: bool = Query(False),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> KnowledgeDocOut:
    doc = KnowledgeService.reindex_document(
        db,
        auth,
        project_id,
        document_id,
        force_reembed=force_reembed,
        async_index=async_index,
        background_tasks=background_tasks,
    )
    return KnowledgeDocOut.model_validate(doc)


@router.post("/projects/{project_id}/knowledge/documents/retry-failed")
def retry_failed_documents(
    project_id: int,
    knowledge_base_id: int | None = Query(None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return KnowledgeService.retry_failed_documents(db, auth, project_id, knowledge_base_id=knowledge_base_id)


@router.post("/projects/{project_id}/knowledge/documents/batch-delete")
def batch_delete_documents(
    project_id: int, body: BatchDocumentIdsRequest, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> dict[str, Any]:
    return KnowledgeService.batch_delete_documents(
        db, auth, project_id, document_ids=body.document_ids, knowledge_base_id=body.knowledge_base_id, hard_delete=body.hard_delete
    )


@router.post("/projects/{project_id}/knowledge/documents/restore")
def restore_documents(
    project_id: int, body: BatchDocumentIdsRequest, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> dict[str, Any]:
    return KnowledgeService.restore_documents(db, auth, project_id, document_ids=body.document_ids, knowledge_base_id=body.knowledge_base_id)


# ─── 项目业务资产授权同步 ──────────────────────────────────────────────────────


@router.post("/projects/{project_id}/knowledge/sync-business-assets", response_model=BusinessAssetSyncOut)
def sync_business_assets(
    project_id: int,
    body: BusinessAssetSyncRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> BusinessAssetSyncOut:
    return KnowledgeService.sync_business_assets(db, auth, project_id, body)


# ─── 混合检索与 Agent 统一检索接口 ────────────────────────────────────────────


@router.get("/projects/{project_id}/knowledge/search")
def search_knowledge(
    project_id: int,
    q: str = Query(..., min_length=1),
    top_k: int = Query(5, ge=1, le=50),
    knowledge_base_id: int | None = Query(None),
    category: str | None = Query(None),
    source_type: str | None = Query(None),
    rerank: bool | None = Query(None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    return KnowledgeService.search(
        db,
        auth,
        project_id,
        query=q,
        top_k=top_k,
        knowledge_base_id=knowledge_base_id,
        categories=[category] if category else None,
        source_types=[source_type] if source_type else None,
        rerank=rerank,
    )


@router.post("/projects/{project_id}/knowledge/search", response_model=AgentKnowledgeSearchResponse)
def hybrid_search_knowledge(
    project_id: int,
    body: KnowledgeSearchRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AgentKnowledgeSearchResponse:
    return KnowledgeService.agent_search(db, auth, project_id, body)
