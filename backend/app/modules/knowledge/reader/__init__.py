"""知识中心阅读底座公共导出入口。"""
from __future__ import annotations

from app.modules.knowledge.reader.catalog import get_catalog, get_document_detail
from app.modules.knowledge.reader.compare import compare_document_versions
from app.modules.knowledge.reader.content import (
    get_document_content,
    get_section_detail,
    get_version_detail,
    list_chunk_page,
    list_sections,
    list_version_page,
)
from app.modules.knowledge.reader.evidence import resolve_evidence
from app.modules.knowledge.reader.overview import get_knowledge_overview
from app.modules.knowledge.reader.projection import build_document_projection, ensure_document_projection
from app.modules.knowledge.reader.router import router

__all__ = [
    "build_document_projection",
    "compare_document_versions",
    "ensure_document_projection",
    "get_catalog",
    "get_document_content",
    "get_document_detail",
    "get_knowledge_overview",
    "get_section_detail",
    "get_version_detail",
    "list_chunk_page",
    "list_sections",
    "list_version_page",
    "resolve_evidence",
    "router",
]
