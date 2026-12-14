"""摘要范围解析、全量成员不可变清单哈希与纯内存任务快照构造器（K04 加固）。

- 严格区分全量授权分母（`total_authorized`）与单批调度上限（`batch_size <= 20`）；
- 按 `id ASC` 有界分页查询全量成员轻量元数据（不载入全文）并计算全量 `input_manifest_hash`；
- 强制校验 `knowledge_base_id` 归属一致性（422 `SCOPE_MISMATCH`）与规范化 `scope_key`；
- 复用子级摘要前强制校验 `is_summary_source_visible` 并排除 `rejected`/`stale`/`ambiguous_legacy`。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSection, KnowledgeSummary
from app.modules.knowledge.summaries.schemas import SummaryJobPreviewRequest, SummaryPayload
from app.modules.knowledge.summaries.visibility import is_summary_source_visible

DEFAULT_MAX_BATCH_DOCUMENTS = 20
HARD_MAX_BATCH_DOCUMENTS = 50
MEMBER_PAGE_SIZE = 200
_EXCLUDED_REUSE_REVIEW_STATUSES = frozenset({"rejected"})
_EXCLUDED_REUSE_VERIFICATION_STATUSES = frozenset({"ambiguous_legacy"})


@dataclass(frozen=True)
class SectionSnap:
    """章节只读内存快照（供无 DB 事务的摘要生成阶段使用）。"""

    id: int
    document_id: int
    document_version: int
    projection_revision: str
    section_key: str
    title: str
    ordinal: int
    heading_path: str
    page_start: int | None
    normalized_text: str
    blocks_json: list[dict[str, Any]]
    source_content_hash: str


@dataclass(frozen=True)
class DocSnap:
    """文档只读内存快照。"""

    id: int
    title: str
    category: str
    current_version: int
    content_hash: str
    knowledge_base_id: int | None


@dataclass(slots=True)
class TaskSnap:
    """单条摘要修订的执行输入快照。"""

    summary_id: int
    project_id: int
    scope_type: str
    scope_key: str
    scope_title: str
    expected_manifest_hash: str
    allow_extractive_fallback: bool
    docs: list[DocSnap] = field(default_factory=list)
    sections_by_doc: dict[int, list[SectionSnap]] = field(default_factory=dict)
    doc_payloads: list[SummaryPayload] = field(default_factory=list)
    failed_doc_units: list[str] = field(default_factory=list)
    category: str = "general"
    total_authorized: int = 0
    remaining_count: int = 0


@dataclass(slots=True)
class ScopePlan:
    """K04 全量授权范围解析结果（分离全量分母与单批调度上限）。"""

    scope_type: str
    scope_key: str
    kb: KnowledgeBase | None
    docs: list[KnowledgeDocument]
    sections_by_doc: dict[int, list[KnowledgeSection]]
    all_members: list[dict[str, Any]]
    total_authorized: int
    selected_count: int
    remaining_count: int
    batch_size: int
    scope_mode: str  # full_scope | explicit_subset
    continuation_available: bool
    filters: dict[str, Any]
    full_manifest: dict[str, Any]
    full_manifest_hash: str


def canonical_hash(obj: Any) -> str:
    """计算规范化 JSON 的确定性 SHA-256 哈希。"""
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def canonicalize_scope_key(
    scope_type: str, *, kb_id: int | None = None, category: str | None = None,
    explicit_doc_ids: list[int] | None = None, doc_version: int | None = None, section_id: int | None = None,
) -> str:
    """基于 `(knowledge_base_id, category, filter_digest)` 规范化 `scope_key`，严禁信任外部 `topic_key`。"""
    norm_ids = sorted({int(i) for i in (explicit_doc_ids or [])})
    if scope_type == "section" and norm_ids and section_id is not None:
        return f"doc:{norm_ids[0]}:v{int(doc_version or 1)}:sec:{int(section_id)}"
    if scope_type == "document":
        if len(norm_ids) == 1:
            return f"doc:{norm_ids[0]}:v{int(doc_version or 1)}"
        digest = canonical_hash({"knowledge_base_id": kb_id, "document_ids": norm_ids})[:12]
        return f"doc_subset:{kb_id if kb_id is not None else 'all'}:{digest}"
    if scope_type == "topic":
        norm_cat = (category or "all").strip().lower() or "all"
        digest = canonical_hash({"knowledge_base_id": kb_id, "category": norm_cat, "document_ids": norm_ids})[:12]
        return f"topic:{kb_id if kb_id is not None else 'all'}:{norm_cat}:{digest}"
    return f"base:{kb_id if kb_id is not None else 0}"


def load_active_sections(db: Session, project_id: int, doc: KnowledgeDocument) -> list[KnowledgeSection]:
    """加载文档当前版本下全部活跃阅读章节（按 ordinal 确定性排序）。"""
    stmt = select(KnowledgeSection).where(
        KnowledgeSection.project_id == project_id, KnowledgeSection.document_id == doc.id,
        KnowledgeSection.document_version == doc.current_version, KnowledgeSection.is_active.is_(True),
    ).order_by(KnowledgeSection.ordinal.asc(), KnowledgeSection.id.asc())
    return list(db.scalars(stmt).all())


def _fetch_member_fingerprints_paged(
    db: Session, *, project_id: int, kb_id: int | None = None, category: str | None = None,
    explicit_doc_ids: list[int] | None = None, page_size: int = MEMBER_PAGE_SIZE,
) -> list[dict[str, Any]]:
    """按 `id ASC` 有界分页查询全量授权成员轻量元数据（严禁全量载入文档正文）。"""
    members: list[dict[str, Any]] = []
    last_id, eff_page = 0, max(10, int(page_size))
    while True:
        stmt = select(
            KnowledgeDocument.id, KnowledgeDocument.current_version, KnowledgeDocument.content_hash,
            KnowledgeDocument.category, KnowledgeDocument.knowledge_base_id,
        ).where(KnowledgeDocument.project_id == project_id, KnowledgeDocument.deleted_at.is_(None), KnowledgeDocument.id > last_id)
        if kb_id is not None:
            stmt = stmt.where(KnowledgeDocument.knowledge_base_id == kb_id)
        if category:
            stmt = stmt.where(KnowledgeDocument.category == category)
        if explicit_doc_ids:
            stmt = stmt.where(KnowledgeDocument.id.in_(explicit_doc_ids))
        rows = db.execute(stmt.order_by(KnowledgeDocument.id.asc()).limit(eff_page)).all()
        if not rows:
            break
        for doc_id, doc_ver, content_hash, doc_cat, doc_kb_id in rows:
            members.append({
                "document_id": int(doc_id), "document_version": int(doc_ver or 1), "content_hash": str(content_hash or ""),
                "category": str(doc_cat or "general"), "knowledge_base_id": int(doc_kb_id) if doc_kb_id is not None else None,
            })
        last_id = int(rows[-1][0])
        if len(rows) < eff_page:
            break
    return members


def build_manifest_for_units(
    scope_type: str, scope_key: str, docs: list[KnowledgeDocument],
    sections_by_doc: dict[int, list[KnowledgeSection]], *, all_members: list[dict[str, Any]] | None = None,
    total_authorized: int | None = None, batch_size: int | None = None, scope_mode: str | None = None,
    filters: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    """构造不可变输入清单与 SHA-256 摘要（支持全量授权成员哈希与单批文档章节明细）。"""
    doc_entries = [
        {
            "document_id": doc.id, "document_version": doc.current_version, "content_hash": doc.content_hash,
            "sections": [
                {"section_id": s.id, "section_key": s.section_key, "projection_revision": s.projection_revision, "content_hash": s.content_hash}
                for s in sections_by_doc.get(doc.id, [])
            ],
        }
        for doc in sorted(docs, key=lambda d: d.id)
    ]
    manifest: dict[str, Any] = {"scope_type": scope_type, "scope_key": scope_key, "documents": doc_entries}
    if all_members is not None:
        tot = int(total_authorized) if total_authorized is not None else len(all_members)
        sel, rem = len(doc_entries), max(0, tot - len(doc_entries))
        manifest.update({
            "scope_mode": scope_mode or "full_scope", "total_authorized": tot, "selected_count": sel,
            "remaining_count": rem, "batch_size": int(batch_size or DEFAULT_MAX_BATCH_DOCUMENTS),
            "continuation_available": rem > 0, "filters": dict(filters or {}), "all_members": list(all_members),
        })
    return manifest, canonical_hash(manifest)


def _resolve_kb_if_specified(db: Session, project_id: int, kb_id: int | None) -> KnowledgeBase | None:
    if kb_id is None:
        return None
    kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == kb_id, KnowledgeBase.project_id == project_id, KnowledgeBase.deleted_at.is_(None)))
    if kb is None:
        raise AppError(404, "KB_NOT_FOUND", f"知识库 #{kb_id} 不存在或已删除")
    return kb


def _validate_explicit_docs_belong_to_kb(db: Session, project_id: int, kb_id: int, doc_ids: list[int]) -> None:
    """校验显式指定的文档全部归属于目标知识库，不匹配时抛出 422 `SCOPE_MISMATCH`。"""
    rows = db.execute(select(KnowledgeDocument.id, KnowledgeDocument.knowledge_base_id).where(
        KnowledgeDocument.project_id == project_id, KnowledgeDocument.id.in_(doc_ids), KnowledgeDocument.deleted_at.is_(None)
    )).all() if doc_ids else []
    mismatched = [int(did) for did, d_kb_id in rows if d_kb_id != kb_id]
    if mismatched:
        raise AppError(422, "SCOPE_MISMATCH", f"指定文档 {mismatched[:5]} 不属于知识库 #{kb_id}，已拒绝跨库摘要请求")


def _resolve_section_plan(db: Session, project_id: int, req: SummaryJobPreviewRequest, kb: KnowledgeBase | None, cap: int) -> ScopePlan:
    if req.section_id is None:
        raise AppError(422, "SECTION_ID_REQUIRED", "章节级摘要必须指定 section_id")
    sec = db.scalar(select(KnowledgeSection).where(KnowledgeSection.id == req.section_id, KnowledgeSection.project_id == project_id, KnowledgeSection.is_active.is_(True)))
    if sec is None:
        raise AppError(404, "SECTION_NOT_FOUND", f"活跃章节 #{req.section_id} 不存在")
    doc = db.scalar(select(KnowledgeDocument).where(KnowledgeDocument.id == sec.document_id, KnowledgeDocument.project_id == project_id, KnowledgeDocument.deleted_at.is_(None)))
    if doc is None:
        raise AppError(404, "DOCUMENT_NOT_FOUND", "所属文档不存在或已删除")
    if kb is not None and doc.knowledge_base_id != kb.id:
        raise AppError(422, "SCOPE_MISMATCH", f"章节 #{req.section_id} 所属文档不属于知识库 #{kb.id}")
    if req.document_id is not None and int(req.document_id) != doc.id:
        raise AppError(422, "SCOPE_MISMATCH", f"章节 #{req.section_id} 不属于文档 #{req.document_id}")
    resolved_kb = kb or (db.get(KnowledgeBase, doc.knowledge_base_id) if doc.knowledge_base_id else None)
    scope_key = canonicalize_scope_key("section", explicit_doc_ids=[doc.id], doc_version=doc.current_version, section_id=sec.id)
    member = {"document_id": doc.id, "document_version": doc.current_version, "content_hash": doc.content_hash, "category": doc.category, "knowledge_base_id": doc.knowledge_base_id}
    filters = {"knowledge_base_id": resolved_kb.id if resolved_kb else None, "section_id": sec.id}
    manifest, digest = build_manifest_for_units("section", scope_key, [doc], {doc.id: [sec]}, all_members=[member], total_authorized=1, batch_size=cap, scope_mode="explicit_subset", filters=filters)
    return ScopePlan(
        scope_type="section", scope_key=scope_key, kb=resolved_kb, docs=[doc], sections_by_doc={doc.id: [sec]},
        all_members=[member], total_authorized=1, selected_count=1, remaining_count=0, batch_size=cap,
        scope_mode="explicit_subset", continuation_available=False, filters=filters, full_manifest=manifest, full_manifest_hash=digest,
    )


def resolve_scope_plan(db: Session, project_id: int, req: SummaryJobPreviewRequest) -> ScopePlan:
    """解析全量授权范围与单批调度切片，校验跨库一致性并计算全量成员不可变清单哈希。"""
    cap = max(1, min(int(req.max_batch_documents or DEFAULT_MAX_BATCH_DOCUMENTS), HARD_MAX_BATCH_DOCUMENTS))
    kb = _resolve_kb_if_specified(db, project_id, req.knowledge_base_id)
    if req.scope_type == "section":
        return _resolve_section_plan(db, project_id, req, kb, cap)
    explicit_ids = list(dict.fromkeys(([int(req.document_id)] if req.document_id is not None else []) + [int(i) for i in req.document_ids]))
    if req.scope_type == "document" and not explicit_ids:
        raise AppError(422, "DOCUMENT_ID_REQUIRED", "文档级摘要必须指定 document_id 或 document_ids")
    if req.scope_type == "base" and kb is None:
        raise AppError(422, "KB_ID_REQUIRED", "知识库级摘要必须指定 knowledge_base_id")
    if kb is not None and explicit_ids:
        _validate_explicit_docs_belong_to_kb(db, project_id, kb.id, explicit_ids)

    category_filter = req.category if req.scope_type == "topic" else None
    all_members = _fetch_member_fingerprints_paged(
        db, project_id=project_id, kb_id=kb.id if kb is not None else None,
        category=category_filter, explicit_doc_ids=explicit_ids or None,
    )
    if not all_members:
        raise AppError(404, "SUMMARY_SCOPE_EMPTY", "当前范围内没有可用的未删除文档")
    selected_ids = [m["document_id"] for m in all_members[:cap]]
    docs = list(db.scalars(select(KnowledgeDocument).where(KnowledgeDocument.project_id == project_id, KnowledgeDocument.id.in_(selected_ids)).order_by(KnowledgeDocument.id.asc())).all())
    if kb is None and len(docs) == 1 and docs[0].knowledge_base_id is not None:
        kb = db.get(KnowledgeBase, docs[0].knowledge_base_id)
    sections_by_doc = {doc.id: load_active_sections(db, project_id, doc) for doc in docs}
    scope_mode = "explicit_subset" if (req.scope_type == "document" or bool(explicit_ids)) else "full_scope"
    scope_key = canonicalize_scope_key(
        req.scope_type, kb_id=kb.id if kb is not None else None, category=category_filter,
        explicit_doc_ids=explicit_ids or ([docs[0].id] if req.scope_type == "document" else None),
        doc_version=docs[0].current_version if len(docs) == 1 else None,
    )
    filters = {"knowledge_base_id": kb.id if kb is not None else None, "category": category_filter, "explicit_doc_ids": sorted(explicit_ids)}
    total_authorized, remaining = len(all_members), max(0, len(all_members) - len(docs))
    manifest, digest = build_manifest_for_units(
        req.scope_type, scope_key, docs, sections_by_doc, all_members=all_members,
        total_authorized=total_authorized, batch_size=cap, scope_mode=scope_mode, filters=filters,
    )
    return ScopePlan(
        scope_type=req.scope_type, scope_key=scope_key, kb=kb, docs=docs, sections_by_doc=sections_by_doc,
        all_members=all_members, total_authorized=total_authorized, selected_count=len(docs),
        remaining_count=remaining, batch_size=cap, scope_mode=scope_mode,
        continuation_available=remaining > 0, filters=filters, full_manifest=manifest, full_manifest_hash=digest,
    )


def build_scope_preview_snapshot(plan: ScopePlan) -> dict[str, Any]:
    """将 `ScopePlan` 导出为 K04 预览/清单快照字典（分离全量分母与单批上限）。"""
    return {
        "scope_type": plan.scope_type, "scope_key": plan.scope_key, "total_authorized": plan.total_authorized,
        "selected_count": plan.selected_count, "remaining_count": plan.remaining_count, "batch_size": plan.batch_size,
        "scope_mode": plan.scope_mode, "continuation_available": plan.continuation_available, "manifest_digest": plan.full_manifest_hash,
    }


def resolve_scope_units(
    db: Session, project_id: int, req: SummaryJobPreviewRequest
) -> tuple[str, KnowledgeBase | None, list[KnowledgeDocument], dict[int, list[KnowledgeSection]], int]:
    """向后兼容入口：解析授权范围文档与活跃章节并返回 `(scope_key, kb, docs, sections_by_doc, remaining)`。"""
    plan = resolve_scope_plan(db, project_id, req)
    return plan.scope_key, plan.kb, plan.docs, plan.sections_by_doc, plan.remaining_count


def compute_live_manifest_hash(db: Session, summary: KnowledgeSummary) -> tuple[str | None, str]:
    """根据当前数据库状态重新计算源文档（含全量授权成员）清单哈希，用于 CAS 围栏校验。"""
    manifest_json = summary.source_manifest_json or {}
    doc_ids = [int(i["document_id"]) for i in (manifest_json.get("documents") or []) if isinstance(i, dict) and "document_id" in i]
    if not doc_ids:
        return None, "摘要输入清单为空"
    docs = list(db.scalars(select(KnowledgeDocument).where(
        KnowledgeDocument.project_id == summary.project_id, KnowledgeDocument.id.in_(doc_ids), KnowledgeDocument.deleted_at.is_(None)
    )).all())
    if len(docs) != len(set(doc_ids)):
        return None, "源文档已被删除或移出当前项目"
    sections_by_doc: dict[int, list[KnowledgeSection]] = {}
    for doc in docs:
        if summary.scope_type == "section" and summary.section_id is not None:
            sec = db.scalar(select(KnowledgeSection).where(
                KnowledgeSection.id == summary.section_id, KnowledgeSection.document_id == doc.id,
                KnowledgeSection.document_version == doc.current_version, KnowledgeSection.is_active.is_(True),
            ))
            if sec is None:
                return None, "目标章节投影已失效或文档版本已更新"
            sections_by_doc[doc.id] = [sec]
        else:
            sections_by_doc[doc.id] = load_active_sections(db, summary.project_id, doc)
    if "all_members" in manifest_json:
        filters = manifest_json.get("filters") if isinstance(manifest_json.get("filters"), dict) else {}
        live_members = _fetch_member_fingerprints_paged(
            db, project_id=summary.project_id, kb_id=filters.get("knowledge_base_id"),
            category=filters.get("category"), explicit_doc_ids=filters.get("explicit_doc_ids") or None,
        )
        return build_manifest_for_units(
            summary.scope_type, summary.scope_key, docs, sections_by_doc, all_members=live_members,
            total_authorized=len(live_members), batch_size=int(manifest_json.get("batch_size") or DEFAULT_MAX_BATCH_DOCUMENTS),
            scope_mode=str(manifest_json.get("scope_mode") or "full_scope"), filters=filters,
        )[1], ""
    return build_manifest_for_units(summary.scope_type, summary.scope_key, docs, sections_by_doc)[1], ""


def load_reusable_document_payloads(
    db: Session, project_id: int, docs: list[KnowledgeDocument]
) -> tuple[list[SummaryPayload], list[str]]:
    """加载可安全复用的当前文档摘要（校验来源可见性，排除 rejected/stale/ambiguous_legacy/旧版本）。"""
    doc_payloads: list[SummaryPayload] = []
    failed_units: list[str] = []
    for d in docs:
        cur_sum = db.scalar(select(KnowledgeSummary).where(
            KnowledgeSummary.project_id == project_id, KnowledgeSummary.scope_type == "document",
            KnowledgeSummary.document_id == d.id, KnowledgeSummary.is_current.is_(True),
            KnowledgeSummary.generation_status.in_(("ready", "partial")),
        ))
        if (
            cur_sum is not None and cur_sum.summary_json and cur_sum.document_version == d.current_version
            and cur_sum.review_status not in _EXCLUDED_REUSE_REVIEW_STATUSES
            and str(cur_sum.verification_status or "") not in _EXCLUDED_REUSE_VERIFICATION_STATUSES
            and is_summary_source_visible(db, cur_sum, project_id)
        ):
            try:
                doc_payloads.append(SummaryPayload.model_validate(cur_sum.summary_json))
                continue
            except Exception:  # noqa: BLE001
                pass
        failed_units.append(f"document:{d.id}")
    return doc_payloads, failed_units


def _build_section_snaps(db: Session, row: KnowledgeSummary, doc: KnowledgeDocument) -> list[SectionSnap]:
    raw_secs = [db.get(KnowledgeSection, row.section_id)] if (row.scope_type == "section" and row.section_id is not None) else load_active_sections(db, row.project_id, doc)
    return [
        SectionSnap(
            id=s.id, document_id=s.document_id, document_version=s.document_version,
            projection_revision=s.projection_revision, section_key=s.section_key, title=s.title,
            ordinal=s.ordinal, heading_path=s.heading_path, page_start=s.page_start,
            normalized_text=s.normalized_text, blocks_json=list(s.blocks_json or []), source_content_hash=s.source_content_hash,
        )
        for s in raw_secs if s is not None
    ]


def build_task_snapshot(db: Session, row: KnowledgeSummary, allow_fallback: bool) -> TaskSnap:
    """将数据库 ORM 对象拷贝为纯内存不可变快照，以便在外部模型调用前关闭 DB 事务。"""
    manifest = row.source_manifest_json or {}
    doc_ids = [int(d["document_id"]) for d in (manifest.get("documents") or [])]
    docs = list(db.scalars(select(KnowledgeDocument).where(KnowledgeDocument.id.in_(doc_ids), KnowledgeDocument.deleted_at.is_(None)).order_by(KnowledgeDocument.id.asc())).all())
    doc_snaps = [DocSnap(id=d.id, title=d.title, category=d.category, current_version=d.current_version, content_hash=d.content_hash, knowledge_base_id=d.knowledge_base_id) for d in docs]
    secs_map = {d.id: _build_section_snaps(db, row, d) for d in docs}
    doc_payloads, failed_units = load_reusable_document_payloads(db, row.project_id, docs) if row.scope_type in ("topic", "base") else ([], [])
    total_auth = int(manifest.get("total_authorized") or len(doc_snaps))
    return TaskSnap(
        summary_id=row.id, project_id=row.project_id, scope_type=row.scope_type, scope_key=row.scope_key,
        scope_title=docs[0].title if len(docs) == 1 else row.scope_key, expected_manifest_hash=row.input_manifest_hash,
        allow_extractive_fallback=allow_fallback, docs=doc_snaps, sections_by_doc=secs_map,
        doc_payloads=doc_payloads, failed_doc_units=failed_units, category=docs[0].category if docs else "general",
        total_authorized=total_auth, remaining_count=int(manifest.get("remaining_count") or max(0, total_auth - len(doc_snaps))),
    )
