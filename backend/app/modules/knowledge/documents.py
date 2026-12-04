"""知识库、文档生命周期、健康诊断、安全重建与业务资产授权同步聚合导出模块。"""
from __future__ import annotations

from app.modules.knowledge.business_sync import sync_business_assets
from app.modules.knowledge.document_lifecycle import (
    create_document,
    list_documents,
    schedule_or_run_index,
    update_document,
    upload_document,
)
from app.modules.knowledge.document_maintenance import (
    batch_delete_documents,
    list_document_versions,
    reparse_or_reindex_document,
    restore_documents,
    retry_failed_documents,
)
from app.modules.knowledge.index_rebuild import preview_kb_rebuild, start_kb_rebuild
from app.modules.knowledge.kb_diagnostics import (
    get_kb_health,
    list_document_chunks,
    list_project_knowledge_models,
    preview_kb_chunking,
    test_project_knowledge_model,
)
from app.modules.knowledge.kb_ops import (
    create_knowledge_base,
    get_doc_or_404,
    get_or_create_default_kb,
    list_knowledge_bases,
    resolve_kb,
    update_knowledge_base,
)

__all__ = [
    "batch_delete_documents",
    "create_document",
    "create_knowledge_base",
    "get_doc_or_404",
    "get_kb_health",
    "get_or_create_default_kb",
    "list_document_chunks",
    "list_document_versions",
    "list_documents",
    "list_knowledge_bases",
    "list_project_knowledge_models",
    "preview_kb_chunking",
    "preview_kb_rebuild",
    "reparse_or_reindex_document",
    "resolve_kb",
    "restore_documents",
    "retry_failed_documents",
    "schedule_or_run_index",
    "start_kb_rebuild",
    "sync_business_assets",
    "test_project_knowledge_model",
    "update_document",
    "update_knowledge_base",
    "upload_document",
]
