"""项目级知识库 CRUD 与基础文档解析辅助。"""
from __future__ import annotations

from datetime import UTC, datetime

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.knowledge.embedding import resolve_embedding_model_config
from app.modules.knowledge.model_lookup import get_active_model_config
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reranking import resolve_rerank_model_config
from app.modules.knowledge.schemas import (
    BUSINESS_ASSET_TYPES,
    ChunkingConfig,
    KnowledgeBaseCreate,
    KnowledgeBaseUpdate,
    RetrievalConfig,
    SummaryConfig,
)
from app.modules.system.service import record_audit


def get_or_create_default_kb(db: Session, *, project_id: int, user_id: int | None) -> KnowledgeBase:
    """获取或自动初始化项目默认知识库（不写死显式绑定，自动继承组织默认模型）。"""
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
        chunking_config_json=ChunkingConfig().model_dump(),
        retrieval_config_json=RetrievalConfig().model_dump(),
        is_default=True,
        created_by=user_id,
    )
    db.add(kb)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(400, "INVALID_KNOWLEDGE_BASE_REFERENCE", "知识库关联的模型或项目引用无效") from exc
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


def _validate_summary_model_id(db: Session, *, org_id: int, model_id: int) -> None:
    """强校验摘要对话模型存在、启用、属于当前组织且为 chat 类型。"""
    cfg = get_active_model_config(db, organization_id=org_id, model_config_id=model_id, expected_kind="chat")
    if cfg is None:
        raise AppError(404, "SUMMARY_MODEL_NOT_FOUND", f"摘要对话模型 #{model_id} 不存在、未启用或不属于当前组织")


def _merge_and_validate_config(existing: dict | None, patch_data: dict, model_cls: type) -> dict:
    """对嵌套配置执行增量合并并做完整 Schema 边界校验，保留未编辑项与兼容字段。"""
    merged = dict(existing or {})
    merged.update(patch_data)
    try:
        validated = model_cls.model_validate(merged)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {"msg": str(exc)}
        raise AppError(422, "INVALID_KNOWLEDGE_CONFIG", f"知识库配置校验失败：{first.get('msg', str(exc))}") from exc
    return validated.model_dump()


def create_knowledge_base(
    db: Session, auth: AuthContext, project_id: int, body: KnowledgeBaseCreate
) -> KnowledgeBase:
    """创建项目级知识库并强校验模型类型归属与业务资产白名单。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    if body.embedding_model_id is not None:
        resolve_embedding_model_config(db, organization_id=org_id, model_config_id=body.embedding_model_id)
    if body.rerank_model_id is not None:
        resolve_rerank_model_config(db, organization_id=org_id, model_config_id=body.rerank_model_id)
    if body.summary_model_id is not None:
        _validate_summary_model_id(db, org_id=org_id, model_id=body.summary_model_id)

    invalid_assets = [a for a in body.authorized_asset_types if a not in BUSINESS_ASSET_TYPES]
    if invalid_assets:
        raise AppError(400, "INVALID_ASSET_TYPE", f"不支持的业务资产类型：{', '.join(invalid_assets)}")

    chunk_cfg = body.chunking_config or ChunkingConfig(
        max_size=body.retrieval_config.chunk_size,
        overlap=body.retrieval_config.chunk_overlap,
    )
    summary_cfg = body.summary_config or SummaryConfig()
    kb = KnowledgeBase(
        project_id=project_id,
        name=body.name.strip(),
        category=body.category.strip() or "general",
        description=body.description.strip(),
        embedding_model_id=body.embedding_model_id,
        rerank_model_id=body.rerank_model_id,
        summary_model_id=body.summary_model_id,
        summary_config_json=summary_cfg.model_dump(),
        chunking_config_json=chunk_cfg.model_dump(),
        retrieval_config_json=body.retrieval_config.model_dump(),
        authorized_asset_types=list(dict.fromkeys(body.authorized_asset_types)),
        is_default=body.is_default,
        created_by=auth.user_id,
    )
    db.add(kb)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(400, "INVALID_KNOWLEDGE_BASE_REFERENCE", "知识库关联的模型或项目引用无效") from exc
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


def _apply_kb_patch_fields(
    db: Session, *, org_id: int, kb: KnowledgeBase, patch: dict
) -> None:
    """校验并应用知识库更新补丁字段（模型绑定、资产白名单与嵌套配置增量合并）。"""
    if patch.get("embedding_model_id") is not None:
        resolve_embedding_model_config(db, organization_id=org_id, model_config_id=patch["embedding_model_id"])
    if patch.get("rerank_model_id") is not None:
        resolve_rerank_model_config(db, organization_id=org_id, model_config_id=patch["rerank_model_id"])
    if patch.get("summary_model_id") is not None:
        _validate_summary_model_id(db, org_id=org_id, model_id=patch["summary_model_id"])
    if "summary_config" in patch:
        sc = patch.pop("summary_config")
        if sc is not None:
            kb.summary_config_json = _merge_and_validate_config(kb.summary_config_json, sc, SummaryConfig)
    if "authorized_asset_types" in patch and patch["authorized_asset_types"] is not None:
        invalid_assets = [a for a in patch["authorized_asset_types"] if a not in BUSINESS_ASSET_TYPES]
        if invalid_assets:
            raise AppError(400, "INVALID_ASSET_TYPE", f"不支持的业务资产类型：{', '.join(invalid_assets)}")
        kb.authorized_asset_types = list(dict.fromkeys(patch.pop("authorized_asset_types")))
    if "retrieval_config" in patch:
        rc = patch.pop("retrieval_config")
        if rc is not None:
            kb.retrieval_config_json = _merge_and_validate_config(kb.retrieval_config_json, rc, RetrievalConfig)
    if "chunking_config" in patch:
        cc = patch.pop("chunking_config")
        if cc is not None:
            kb.chunking_config_json = _merge_and_validate_config(kb.chunking_config_json, cc, ChunkingConfig)
    for k, v in patch.items():
        setattr(kb, k, v)


def update_knowledge_base(
    db: Session, auth: AuthContext, project_id: int, kb_id: int, body: KnowledgeBaseUpdate
) -> KnowledgeBase:
    """更新知识库配置；变更 Embedding 或分块策略时标记待重建，绝不静默混用已有向量空间。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    kb = resolve_kb(db, project_id=project_id, kb_id=kb_id, user_id=auth.user_id)
    patch = body.model_dump(exclude_unset=True)
    old_emb_id = kb.embedding_model_id
    old_chunk_cfg = dict(kb.chunking_config_json or {})
    emb_changed_in_patch = "embedding_model_id" in patch

    _apply_kb_patch_fields(db, org_id=org_id, kb=kb, patch=patch)

    has_active_docs = bool(
        db.scalar(
            select(func.count(KnowledgeDocument.id)).where(
                KnowledgeDocument.knowledge_base_id == kb.id,
                KnowledgeDocument.deleted_at.is_(None),
            )
        )
        or 0
    )
    if has_active_docs:
        if emb_changed_in_patch and kb.embedding_model_id != old_emb_id:
            kb.rebuild_required = True
            kb.rebuild_reason = "Embedding 模型绑定已变更，需执行安全代际重建以切换向量空间"
        elif kb.chunking_config_json != old_chunk_cfg and old_chunk_cfg:
            kb.rebuild_required = True
            kb.rebuild_reason = "分块策略已调整，需执行重建以刷新已有文档切片"

    kb.updated_at = datetime.now(UTC)
    record_audit(
        db,
        action="knowledge.kb.update",
        resource_type="knowledge_base",
        resource_id=kb.id,
        summary=f"更新项目知识库配置：{kb.name}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(400, "INVALID_KNOWLEDGE_BASE_REFERENCE", "知识库关联的模型引用无效") from exc
    db.refresh(kb)
    return kb
