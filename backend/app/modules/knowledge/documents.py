"""知识库与文档全生命周期管理向后兼容导出门面。

职责已按领域拆分：
- 项目级知识库管理与通用查询 -> `kb_ops.py`
- 文档创建/上传/更新/版本/重解析/重试/回收站 -> `document_lifecycle.py`
- 项目业务资产授权同步 -> `business_sync.py`
"""
from __future__ import annotations

from app.modules.knowledge.business_sync import (
    collect_authorized_business_items as _collect_authorized_business_items,
)
from app.modules.knowledge.business_sync import sync_business_assets
from app.modules.knowledge.document_lifecycle import (
    create_document,
    list_documents,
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
from app.modules.knowledge.kb_ops import (
    create_knowledge_base,
    list_knowledge_bases,
    update_knowledge_base,
)

__all__ = [
    "_collect_authorized_business_items",
    "batch_delete_documents",
    "create_document",
    "create_knowledge_base",
    "list_document_versions",
    "list_documents",
    "list_knowledge_bases",
    "reparse_or_reindex_document",
    "restore_documents",
    "retry_failed_documents",
    "sync_business_assets",
    "update_document",
    "update_knowledge_base",
    "upload_document",
]
