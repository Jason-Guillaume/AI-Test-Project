"""知识中心阅读底座 REST API 路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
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
from app.modules.knowledge.reader.schemas import (
    CatalogPageOut,
    ChunkPageOut,
    DocumentContentPageOut,
    DocumentDetailOut,
    EvidenceResolveOut,
    KnowledgeOverviewOut,
    SectionDetailOut,
    SectionPageOut,
    VersionCompareOut,
    VersionDetailOut,
    VersionPageOut,
)

router = APIRouter(tags=["knowledge-center"])


@router.get("/projects/{project_id}/knowledge/overview", response_model=KnowledgeOverviewOut)
def get_overview_endpoint(
    project_id: int,
    knowledge_base_id: int | None = Query(None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> KnowledgeOverviewOut:
    """获取知识中心概览统计、主题分组、最近更新与健康检查建议。"""
    return get_knowledge_overview(db, auth, project_id, knowledge_base_id=knowledge_base_id)


@router.get("/projects/{project_id}/knowledge/catalog", response_model=CatalogPageOut)
def get_catalog_endpoint(
    project_id: int,
    knowledge_base_id: int | None = Query(None),
    category: str | None = Query(None),
    source_type: str | None = Query(None),
    parse_status: str | None = Query(None),
    summary_status: str | None = Query(None),
    review_status: str | None = Query(None),
    q: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> CatalogPageOut:
    """分页查询知识文档目录（不含正文与向量数据）。"""
    return get_catalog(
        db,
        auth,
        project_id,
        knowledge_base_id=knowledge_base_id,
        category=category,
        source_type=source_type,
        parse_status=parse_status,
        summary_status=summary_status,
        review_status=review_status,
        q=q,
        page=page,
        page_size=page_size,
    )


@router.get("/projects/{project_id}/knowledge/documents/{document_id}", response_model=DocumentDetailOut)
def get_document_detail_endpoint(
    project_id: int,
    document_id: int,
    version: int | None = Query(None, ge=1),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DocumentDetailOut:
    """获取受保护知识文档详情与指定版本（默认当前版）阅读投影元数据。"""
    return get_document_detail(db, auth, project_id, document_id, version=version)


@router.get("/projects/{project_id}/knowledge/documents/{document_id}/sections", response_model=SectionPageOut)
def list_sections_endpoint(
    project_id: int,
    document_id: int,
    version: int | None = Query(None, ge=1),
    parent_section_id: int | None = Query(None, ge=1),
    root_only: bool = Query(False),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SectionPageOut:
    """分页查询文档章节树节点。"""
    return list_sections(
        db,
        auth,
        project_id,
        document_id,
        version=version,
        parent_section_id=parent_section_id,
        root_only=root_only,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/projects/{project_id}/knowledge/documents/{document_id}/sections/{section_id}",
    response_model=SectionDetailOut,
)
def get_section_detail_endpoint(
    project_id: int,
    document_id: int,
    section_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SectionDetailOut:
    """获取单章节详情、规范化原文块及当前摘要。"""
    return get_section_detail(db, auth, project_id, document_id, section_id)


@router.get(
    "/projects/{project_id}/knowledge/documents/{document_id}/content",
    response_model=DocumentContentPageOut,
)
def get_document_content_endpoint(
    project_id: int,
    document_id: int,
    version: int | None = Query(None, ge=1),
    section_id: int | None = Query(None, ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    max_bytes: int = Query(65536, ge=1024, le=65536),
    cursor: str | None = Query(None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DocumentContentPageOut:
    """按游标分页获取文档有界规范化原文块（字节上限 64KB）。"""
    return get_document_content(
        db,
        auth,
        project_id,
        document_id,
        version=version,
        section_id=section_id,
        page=page,
        page_size=page_size,
        max_bytes=max_bytes,
        cursor=cursor,
    )


@router.get(
    "/projects/{project_id}/knowledge/documents/{document_id}/chunk-page",
    response_model=ChunkPageOut,
)
def list_chunk_page_endpoint(
    project_id: int,
    document_id: int,
    version: int | None = Query(None, ge=1),
    section_path: str | None = Query(None),
    chunk_type: str | None = Query(None),
    include_inactive: bool = Query(False),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ChunkPageOut:
    """分页查询文档技术切片明细（不含向量数组）。"""
    return list_chunk_page(
        db,
        auth,
        project_id,
        document_id,
        version=version,
        section_path=section_path,
        chunk_type=chunk_type,
        include_inactive=include_inactive,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/projects/{project_id}/knowledge/documents/{document_id}/version-page",
    response_model=VersionPageOut,
)
def list_version_page_endpoint(
    project_id: int,
    document_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> VersionPageOut:
    """分页查询文档历史版本列表。"""
    return list_version_page(db, auth, project_id, document_id, page=page, page_size=page_size)


@router.get(
    "/projects/{project_id}/knowledge/documents/{document_id}/version-page/{version_number}",
    response_model=VersionDetailOut,
)
def get_version_detail_endpoint(
    project_id: int,
    document_id: int,
    version_number: int,
    max_bytes: int = Query(32768, ge=1024, le=65536),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> VersionDetailOut:
    """获取单版本元信息及有界内容预览。"""
    return get_version_detail(db, auth, project_id, document_id, version_number, max_bytes=max_bytes)


@router.get(
    "/projects/{project_id}/knowledge/documents/{document_id}/compare",
    response_model=VersionCompareOut,
)
def compare_versions_endpoint(
    project_id: int,
    document_id: int,
    from_version: int = Query(..., ge=1),
    to_version: int = Query(..., ge=1),
    max_lines: int = Query(400, ge=10, le=2000),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> VersionCompareOut:
    """对比同一文档两个版本的规范化原文差异及摘要变化。"""
    return compare_document_versions(
        db,
        auth,
        project_id,
        document_id,
        from_version=from_version,
        to_version=to_version,
        max_lines=max_lines,
    )


@router.get("/projects/{project_id}/knowledge/evidence/resolve", response_model=EvidenceResolveOut)
def resolve_evidence_endpoint(
    project_id: int,
    document_id: int = Query(..., ge=1),
    document_version: int = Query(..., ge=1),
    section_id: int = Query(..., ge=1),
    block_id: str = Query(..., min_length=1),
    start_offset: int | None = Query(None, ge=0),
    end_offset: int | None = Query(None, ge=0),
    excerpt_hash: str | None = Query(None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> EvidenceResolveOut:
    """按不可变证据锚点解析并校验规范化原文摘录。"""
    return resolve_evidence(
        db,
        auth,
        project_id,
        document_id=document_id,
        document_version=document_version,
        section_id=section_id,
        block_id=block_id,
        start_offset=start_offset,
        end_offset=end_offset,
        excerpt_hash=excerpt_hash,
    )
