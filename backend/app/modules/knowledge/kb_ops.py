"""项目级知识库管理与通用文档查询辅助。"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.knowledge.embedding import resolve_embedding_model_config
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reranking import resolve_rerank_model_config
from app.modules.knowledge.schemas import (
    BUSINESS_ASSET_TYPES,
    KnowledgeBaseCreate,
    KnowledgeBaseUpdate,
)
from app.modules.system.service import record_audit


def get_or_create_default_kb(db: Session, *, project_id: int, user_id: int | None) -> KnowledgeBase:
    """获取或自动初始化项目默认知识库。"""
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


def resolve_kb(db: Session, *, project_id: int, kb_id: int | None, user_id: int | None) -> KnowledgeBase:
    """按项目边界解析知识库，未指定时返回项目默认知识库。"""
    if kb_id is None:
        return get_or_create_default_kb(db, project_id=project_id, user_id=user_id)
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


def get_doc_or_404(
    db: Session, *, project_id: int, document_id: int, include_deleted: bool = False
) -> KnowledgeDocument:
    """按项目隔离获取知识文档，不存在或越权统一返回 404。"""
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


def list_knowledge_bases(
    db: Session, auth: AuthContext, project_id: int, *, category: str | None = None
) -> list[KnowledgeBase]:
    """查询项目下的全部知识库。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    stmt = select(KnowledgeBase).where(KnowledgeBase.project_id == project_id, KnowledgeBase.deleted_at.is_(None))
    if category:
        stmt = stmt.where(KnowledgeBase.category == category)
    return list(db.scalars(stmt.order_by(KnowledgeBase.is_default.desc(), KnowledgeBase.id.desc())).all())


def create_knowledge_base(
    db: Session, auth: AuthContext, project_id: int, body: KnowledgeBaseCreate
) -> KnowledgeBase:
    """创建项目级知识库并校验模型归属与业务资产白名单。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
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
    """更新知识库模型绑定、检索配置与授权资产白名单。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    kb = resolve_kb(db, project_id=project_id, kb_id=kb_id, user_id=auth.user_id)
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
