"""知识库模型生效态诊断、授权模型测试、分块实时预览与切片查询服务。"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.knowledge.chunking import run_chunking_pipeline
from app.modules.knowledge.embedding import probe_embedding_model, resolve_effective_embedding_model
from app.modules.knowledge.kb_ops import get_doc_or_404, resolve_kb
from app.modules.knowledge.model_lookup import (
    ModelConfigRecord,
    compute_embedding_fingerprint,
    get_active_model_config,
    list_org_models_by_kind,
)
from app.modules.knowledge.models import KnowledgeBase, KnowledgeChunk, KnowledgeDocument
from app.modules.knowledge.parsers import parse_document
from app.modules.knowledge.reranking import probe_rerank_model, resolve_effective_rerank_model
from app.modules.knowledge.schemas import (
    ChunkingConfig,
    ChunkPreviewItemOut,
    ChunkPreviewRequest,
    ChunkPreviewResponse,
    EffectiveModelBindingOut,
    KnowledgeBaseHealthOut,
    KnowledgeModelOptionOut,
)


def _record_to_binding(rec: ModelConfigRecord | None, source: str, kind: str) -> EffectiveModelBindingOut:
    if rec is None:
        return EffectiveModelBindingOut(model_kind=kind, source="unavailable")
    probe = rec.capability_probe_json or {}
    return EffectiveModelBindingOut(
        model_kind=kind,
        source=source,  # type: ignore[arg-type]
        model_config_id=rec.id,
        name=rec.name,
        provider=rec.provider,
        model_id=rec.model_id,
        last_health_status=rec.last_health_status,
        probed_dimension=probe.get("dimension"),
        probed_protocol=str(probe.get("protocol") or ""),
        last_tested_at=rec.last_tested_at,
    )


def _detect_default_drift(kb: KnowledgeBase, eff_emb: ModelConfigRecord | None) -> tuple[bool, str]:
    """检测组织默认模型变更或已冻结向量指纹漂移（禁止静默切换活跃索引空间）。"""
    if kb.rebuild_required:
        return True, kb.rebuild_reason
    if not kb.active_embedding_fingerprint or eff_emb is None:
        return False, ""
    if kb.active_embedding_model_id is not None and eff_emb.id != kb.active_embedding_model_id:
        return True, f"当前生效模型 ({eff_emb.model_id}) 与活跃索引冻结模型 ({kb.active_embedding_model}) 不一致，需安全重建"
    if kb.active_embedding_dim:
        expected_fp = compute_embedding_fingerprint(eff_emb, kb.active_embedding_dim)
        if expected_fp != kb.active_embedding_fingerprint:
            return True, "当前生效模型指纹与活跃索引冻结指纹不一致，需安全重建"
    return False, ""


def get_kb_health(db: Session, auth: AuthContext, project_id: int, kb_id: int) -> KnowledgeBaseHealthOut:
    """汇总知识库生效模型、代际指纹漂移状态及解析/关键词/向量覆盖度。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="viewer")
    kb = resolve_kb(db, project_id=project_id, kb_id=kb_id, user_id=auth.user_id)
    eff_emb, emb_src = resolve_effective_embedding_model(db, organization_id=org_id, kb_model_id=kb.embedding_model_id)
    eff_rr, rr_src = resolve_effective_rerank_model(db, organization_id=org_id, kb_model_id=kb.rerank_model_id)

    docs = list(
        db.scalars(
            select(KnowledgeDocument).where(
                KnowledgeDocument.project_id == project_id,
                KnowledgeDocument.knowledge_base_id == kb.id,
                KnowledgeDocument.deleted_at.is_(None),
            )
        ).all()
    )
    chunk_base = select(func.count(KnowledgeChunk.id)).where(
        KnowledgeChunk.project_id == project_id,
        KnowledgeChunk.knowledge_base_id == kb.id,
        KnowledgeChunk.index_generation == kb.active_index_generation,
        KnowledgeChunk.is_active.is_(True),
    )
    total_chunks = int(db.scalar(chunk_base) or 0)
    vec_chunks = int(db.scalar(chunk_base.where(KnowledgeChunk.embedding.is_not(None))) or 0)

    rebuild_req, rebuild_reason = _detect_default_drift(kb, eff_emb)
    kw_only_docs = sum(1 for d in docs if d.index_status == "indexed" and d.vector_status != "indexed")
    if kw_only_docs > 0 and eff_emb is not None and not rebuild_req:
        rebuild_req = True
        rebuild_reason = f"存在 {kw_only_docs} 篇仅关键词索引文档，绑定 Embedding 后可执行向量回填"

    return KnowledgeBaseHealthOut(
        knowledge_base_id=kb.id,
        active_index_generation=kb.active_index_generation,
        active_embedding_fingerprint=kb.active_embedding_fingerprint,
        active_embedding_dim=kb.active_embedding_dim,
        active_embedding_model=kb.active_embedding_model,
        rebuild_required=rebuild_req,
        rebuild_reason=rebuild_reason,
        effective_embedding=_record_to_binding(eff_emb, emb_src, "embedding"),
        effective_rerank=_record_to_binding(eff_rr, rr_src, "rerank"),
        total_documents=len(docs),
        parsed_documents=sum(1 for d in docs if d.parse_status == "parsed"),
        keyword_indexed_documents=sum(1 for d in docs if d.keyword_status == "indexed"),
        vector_indexed_documents=sum(1 for d in docs if d.vector_status == "indexed"),
        failed_documents=sum(1 for d in docs if d.index_status == "failed"),
        keyword_only_documents=kw_only_docs,
        stale_generation_documents=sum(1 for d in docs if d.index_generation != kb.active_index_generation),
        total_active_chunks=total_chunks,
        vector_active_chunks=vec_chunks,
        vector_coverage_ratio=round(vec_chunks / total_chunks, 4) if total_chunks > 0 else 0.0,
    )


def list_project_knowledge_models(
    db: Session, auth: AuthContext, project_id: int, *, model_kind: str | None = None
) -> list[KnowledgeModelOptionOut]:
    """列出当前项目所属组织已启用的 Embedding / Rerank 模型（不返回任何明文凭据）。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="viewer")
    records = list_org_models_by_kind(db, organization_id=org_id, model_kind=model_kind)
    allowed_kinds = {"chat"} if model_kind == "chat" else {"embedding", "rerank"}
    out: list[KnowledgeModelOptionOut] = []
    for rec in records:
        if rec.model_kind not in allowed_kinds:
            continue
        probe = rec.capability_probe_json or {}
        out.append(
            KnowledgeModelOptionOut(
                id=rec.id,
                name=rec.name,
                provider=rec.provider,
                model_kind=rec.model_kind,
                model_id=rec.model_id,
                base_url=rec.base_url,
                masked_api_key=rec.masked_api_key,
                is_default=rec.is_default,
                is_active=rec.is_active,
                last_health_status=rec.last_health_status,
                last_tested_at=rec.last_tested_at,
                probed_dimension=probe.get("dimension"),
                probed_protocol=str(probe.get("protocol") or ""),
                capability_probe_json=probe,
            )
        )
    return out


def _probe_chat_summary_model(rec: ModelConfigRecord) -> dict[str, Any]:
    """对摘要 Chat 模型执行零付费配置、凭据与出站安全诊断（避免隐式触发计费调用）。"""
    if rec.provider == "test_double":
        return {
            "ok": True,
            "model_kind": "chat",
            "provider": rec.provider,
            "model_id": rec.model_id,
            "detail": f"摘要模型 [{rec.name}] 确定性测试替身校验通过（零付费调用）",
        }
    base_url = (rec.base_url or "").strip()
    parsed = urlparse(base_url)
    if not base_url or parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return {"ok": False, "model_kind": "chat", "detail": f"摘要模型 [{rec.name}] 接口地址无效：{base_url or '未配置'}"}
    host = (parsed.hostname or "").lower()
    if host in {"localhost", "127.0.0.1", "0.0.0.0", "169.254.169.254", "::1"}:
        return {"ok": False, "model_kind": "chat", "detail": f"摘要模型 [{rec.name}] 出站地址命中内网安全拦截：{host}"}
    if rec.encrypted_api_key:
        try:
            decrypt_secret(rec.encrypted_api_key)
        except Exception:  # noqa: BLE001
            return {"ok": False, "model_kind": "chat", "detail": f"摘要模型 [{rec.name}] API 密钥解密失败，请重新配置"}
    return {
        "ok": True,
        "model_kind": "chat",
        "provider": rec.provider,
        "model_id": rec.model_id,
        "detail": f"摘要模型 [{rec.name}] 配置、凭据与出站安全校验通过（未产生模型计费调用）",
    }


def test_project_knowledge_model(
    db: Session, auth: AuthContext, project_id: int, model_id: int
) -> dict[str, Any]:
    """在知识库配置上下文中按模型类型路由探针（支持 Embedding / Rerank / Chat 摘要模型）。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    rec = get_active_model_config(db, organization_id=org_id, model_config_id=model_id)
    if rec is None:
        raise AppError(404, "MODEL_NOT_FOUND", "模型配置不存在或无权访问")
    if rec.model_kind == "embedding":
        return {**probe_embedding_model(rec), "model_kind": "embedding"}
    if rec.model_kind == "rerank":
        return {**probe_rerank_model(rec), "model_kind": "rerank"}
    if rec.model_kind == "chat":
        return _probe_chat_summary_model(rec)
    raise AppError(400, "MODEL_KIND_MISMATCH", f"模型 [{rec.name}] 类型为 {rec.model_kind}，不支持知识中心探针测试")


def preview_kb_chunking(
    db: Session, auth: AuthContext, project_id: int, kb_id: int, body: ChunkPreviewRequest
) -> ChunkPreviewResponse:
    """实时预览当前知识库分块策略下的切片结果、Token 分布与结构溯源。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    kb = resolve_kb(db, project_id=project_id, kb_id=kb_id, user_id=auth.user_id)
    cc = body.chunking_config or (
        ChunkingConfig.model_validate(kb.chunking_config_json) if kb.chunking_config_json else ChunkingConfig()
    )
    parsed = parse_document(raw_text=body.content, source_type=body.source_type)
    outcome = run_chunking_pipeline(
        parsed=parsed,
        title=body.title,
        strategy=cc.strategy,
        unit=cc.unit,
        max_size=cc.max_size,
        overlap=cc.overlap,
        max_embedding_tokens=cc.max_embedding_tokens,
        tokenizer_name=cc.tokenizer_name,
        include_metadata_prefix=cc.include_metadata_prefix,
    )
    items = [
        ChunkPreviewItemOut(
            chunk_index=d.chunk_index,
            section_path=d.section_path,
            page_number=d.page_number,
            chunk_type=d.chunk_type,
            token_count=d.token_count,
            char_count=len(d.content),
            content=d.content,
            doc_item_refs=d.doc_item_refs,
        )
        for d in outcome.drafts[:100]
    ]
    return ChunkPreviewResponse(
        parser_used=outcome.parser_used,
        chunker_used=outcome.chunker_used,
        fallback_reason=outcome.fallback_reason,
        estimated_chunks=len(outcome.drafts),
        max_token_count=max((d.token_count for d in outcome.drafts), default=0),
        max_embedding_tokens=cc.max_embedding_tokens,
        items=items,
    )


def list_document_chunks(
    db: Session, auth: AuthContext, project_id: int, document_id: int, *, include_inactive: bool = False
) -> list[KnowledgeChunk]:
    """查询指定知识文档的分块与溯源明细（支持查看原文与切分边界）。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    doc = get_doc_or_404(db, project_id=project_id, document_id=document_id, include_deleted=True)
    stmt = select(KnowledgeChunk).where(
        KnowledgeChunk.project_id == project_id,
        KnowledgeChunk.document_id == doc.id,
    )
    if not include_inactive:
        stmt = stmt.where(KnowledgeChunk.is_active.is_(True))
    return list(db.scalars(stmt.order_by(KnowledgeChunk.index_generation.desc(), KnowledgeChunk.chunk_index.asc())).all())
