"""摘要范围解析、全量成员不可变清单哈希与跨批游标计划器（IC02/IC03）。

- 严格区分全量授权分母（`total_authorized`）与单批调度上限（`batch_size <= 20`），支持 `after_document_id` 确定性游标续批；
- 按 `id ASC` 有界分页查询全量成员轻量元数据（含 `projection_revision`）并计算全量 `input_manifest_hash` 与跨批不变 `scope_digest`；
- 强制校验 `knowledge_base_id` 归属一致性（422 `SCOPE_MISMATCH`）与规范化 `scope_key`；
- 快照与可复用子摘要加载委托给 `snapshots.py` 并在此重导出以保持兼容。
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSection, KnowledgeSummary
from app.modules.knowledge.summaries.schemas import SummaryJobPreviewRequest
from app.modules.knowledge.summaries.snapshots import (
    DocSnap,
    SectionSnap,
    TaskSnap,
    build_task_snapshot,
    load_active_sections,
    load_reusable_document_payloads,
    load_reusable_document_payloads_with_meta,
)

DEFAULT_MAX_BATCH_DOCUMENTS = 20
HARD_MAX_BATCH_DOCUMENTS = 50
MEMBER_PAGE_SIZE = 200

__all__ = [
    "DEFAULT_MAX_BATCH_DOCUMENTS",
    "HARD_MAX_BATCH_DOCUMENTS",
    "MEMBER_PAGE_SIZE",
    "DocSnap",
    "ScopePlan",
    "SectionSnap",
    "TaskSnap",
    "build_manifest_for_units",
    "build_scope_preview_snapshot",
    "build_task_snapshot",
    "canonical_hash",
    "canonicalize_scope_key",
    "compute_live_manifest_hash",
    "compute_live_scope_membership_digest",
    "compute_scope_membership_digest",
    "load_active_sections",
    "load_reusable_document_payloads",
    "load_reusable_document_payloads_with_meta",
    "resolve_scope_plan",
    "resolve_scope_units",
]


@dataclass(slots=True)
class ScopePlan:
    """全量授权范围解析结果（分离全量分母、单批调度上限与确定性续批游标）。"""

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
    scope_digest: str = ""
    after_document_id: int | None = None
    next_after_document_id: int | None = None
    batch_index: int = 1
    total_batches: int = 1
    processed_before_batch: int = 0


def canonical_hash(obj: Any) -> str:
    """计算规范化 JSON 的确定性 SHA-256 哈希。"""
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def compute_scope_membership_digest(
    scope_type: str, scope_key: str, filters: dict[str, Any], all_members: list[dict[str, Any]]
) -> str:
    """计算跨批次不变的全量授权成员指纹（用于多批续跑成员漂移检测）。"""
    return canonical_hash({
        "scope_type": scope_type, "scope_key": scope_key,
        "filters": dict(filters or {}), "all_members": list(all_members),
    })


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


def _load_projection_revisions_map(db: Session, project_id: int, doc_ver_pairs: list[tuple[int, int]]) -> dict[int, str]:
    """批量加载文档当前版本的活跃阅读投影版本号（零正文加载）。"""
    if not doc_ver_pairs:
        return {}
    doc_ids = [d for d, _ in doc_ver_pairs]
    ver_by_doc = dict(doc_ver_pairs)
    rows = db.execute(
        select(KnowledgeSection.document_id, KnowledgeSection.document_version, KnowledgeSection.projection_revision)
        .where(
            KnowledgeSection.project_id == project_id,
            KnowledgeSection.document_id.in_(doc_ids),
            KnowledgeSection.is_active.is_(True),
        )
        .order_by(KnowledgeSection.document_id.asc(), KnowledgeSection.ordinal.asc(), KnowledgeSection.id.asc())
    ).all()
    proj_map: dict[int, str] = {}
    for doc_id, doc_ver, proj_rev in rows:
        did = int(doc_id)
        if did not in proj_map and int(doc_ver or 1) == ver_by_doc.get(did):
            proj_map[did] = str(proj_rev or "")
    return proj_map


def _fetch_member_fingerprints_paged(
    db: Session, *, project_id: int, kb_id: int | None = None, category: str | None = None,
    explicit_doc_ids: list[int] | None = None, page_size: int = MEMBER_PAGE_SIZE,
) -> list[dict[str, Any]]:
    """按 `id ASC` 有界分页查询全量授权成员轻量元数据（含 `projection_revision`，不载入全文）。"""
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
        proj_map = _load_projection_revisions_map(db, project_id, [(int(r[0]), int(r[1] or 1)) for r in rows])
        for doc_id, doc_ver, content_hash, doc_cat, doc_kb_id in rows:
            did = int(doc_id)
            members.append({
                "document_id": did, "document_version": int(doc_ver or 1), "content_hash": str(content_hash or ""),
                "projection_revision": proj_map.get(did, ""),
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
    filters: dict[str, Any] | None = None, cursor: dict[str, Any] | None = None,
    reused_children: list[dict[str, Any]] | None = None, remaining_count: int | None = None,
) -> tuple[dict[str, Any], str]:
    """构造不可变输入清单（v2，兼容 v1）与 SHA-256 摘要。"""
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
    manifest: dict[str, Any] = {"manifest_version": 2, "scope_type": scope_type, "scope_key": scope_key, "documents": doc_entries}
    if all_members is not None:
        tot = int(total_authorized) if total_authorized is not None else len(all_members)
        sel = len(doc_entries)
        rem = int(remaining_count) if remaining_count is not None else max(0, tot - sel)
        manifest.update({
            "scope_mode": scope_mode or "full_scope", "total_authorized": tot, "selected_count": sel,
            "remaining_count": rem, "batch_size": int(batch_size or DEFAULT_MAX_BATCH_DOCUMENTS),
            "continuation_available": rem > 0, "filters": dict(filters or {}), "all_members": list(all_members),
        })
    if cursor is not None:
        manifest["cursor"] = dict(cursor)
    if reused_children is not None:
        manifest["reused_children"] = list(reused_children)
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
    member = {
        "document_id": doc.id, "document_version": doc.current_version, "content_hash": doc.content_hash,
        "projection_revision": sec.projection_revision, "category": doc.category, "knowledge_base_id": doc.knowledge_base_id,
    }
    filters = {"knowledge_base_id": resolved_kb.id if resolved_kb else None, "section_id": sec.id}
    cursor = {"after_document_id": None, "next_after_document_id": None, "batch_index": 1, "total_batches": 1}
    manifest, digest = build_manifest_for_units(
        "section", scope_key, [doc], {doc.id: [sec]}, all_members=[member], total_authorized=1,
        batch_size=cap, scope_mode="explicit_subset", filters=filters, cursor=cursor, remaining_count=0,
    )
    return ScopePlan(
        scope_type="section", scope_key=scope_key, kb=resolved_kb, docs=[doc], sections_by_doc={doc.id: [sec]},
        all_members=[member], total_authorized=1, selected_count=1, remaining_count=0, batch_size=cap,
        scope_mode="explicit_subset", continuation_available=False, filters=filters, full_manifest=manifest,
        full_manifest_hash=digest, scope_digest=compute_scope_membership_digest("section", scope_key, filters, [member]),
    )


def resolve_scope_plan(db: Session, project_id: int, req: SummaryJobPreviewRequest) -> ScopePlan:
    """解析全量授权范围与单批调度切片（支持 `after_document_id` 确定性游标续批）。"""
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
    after_id = getattr(req, "after_document_id", None)
    eligible = [m for m in all_members if m["document_id"] > int(after_id)] if after_id is not None else all_members
    if not eligible:
        raise AppError(409, "CONTINUATION_CURSOR_EXHAUSTED", "指定游标之后已无剩余可处理文档")
    processed_before = len(all_members) - len(eligible)
    selected_ids = [m["document_id"] for m in eligible[:cap]]
    docs = list(db.scalars(select(KnowledgeDocument).where(KnowledgeDocument.project_id == project_id, KnowledgeDocument.id.in_(selected_ids)).order_by(KnowledgeDocument.id.asc())).all())
    if kb is None and req.scope_type == "document" and len(docs) == 1 and docs[0].knowledge_base_id is not None:
        kb = db.get(KnowledgeBase, docs[0].knowledge_base_id)
    sections_by_doc = {doc.id: load_active_sections(db, project_id, doc) for doc in docs}
    scope_mode = "explicit_subset" if (req.scope_type == "document" or bool(explicit_ids)) else "full_scope"
    scope_key = canonicalize_scope_key(
        req.scope_type, kb_id=kb.id if kb is not None else None, category=category_filter,
        explicit_doc_ids=explicit_ids or ([docs[0].id] if req.scope_type == "document" else None),
        doc_version=docs[0].current_version if len(docs) == 1 else None,
    )
    filters = {"knowledge_base_id": kb.id if kb is not None else None, "category": category_filter, "explicit_doc_ids": sorted(explicit_ids)}
    total_authorized, remaining = len(all_members), max(0, len(eligible) - len(docs))
    next_after = docs[-1].id if (docs and remaining > 0) else None
    total_batches = max(1, math.ceil(total_authorized / cap))
    batch_index = min(total_batches, (processed_before // cap) + 1)
    cursor = {"after_document_id": after_id, "next_after_document_id": next_after, "batch_index": batch_index, "total_batches": total_batches}
    manifest, digest = build_manifest_for_units(
        req.scope_type, scope_key, docs, sections_by_doc, all_members=all_members, total_authorized=total_authorized,
        batch_size=cap, scope_mode=scope_mode, filters=filters, cursor=cursor, remaining_count=remaining,
    )
    return ScopePlan(
        scope_type=req.scope_type, scope_key=scope_key, kb=kb, docs=docs, sections_by_doc=sections_by_doc,
        all_members=all_members, total_authorized=total_authorized, selected_count=len(docs),
        remaining_count=remaining, batch_size=cap, scope_mode=scope_mode, continuation_available=remaining > 0,
        filters=filters, full_manifest=manifest, full_manifest_hash=digest,
        scope_digest=compute_scope_membership_digest(req.scope_type, scope_key, filters, all_members),
        after_document_id=after_id, next_after_document_id=next_after, batch_index=batch_index,
        total_batches=total_batches, processed_before_batch=processed_before,
    )


def build_scope_preview_snapshot(plan: ScopePlan) -> dict[str, Any]:
    """将 `ScopePlan` 导出为预览/清单快照字典（分离全量分母与单批上限）。"""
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


def compute_live_scope_membership_digest(db: Session, summary: KnowledgeSummary) -> str:
    """根据数据库实时状态重算全量授权成员指纹（用于多批成员漂移检测）。"""
    manifest_json = summary.source_manifest_json or {}
    if "all_members" not in manifest_json:
        return ""
    filters = manifest_json.get("filters") if isinstance(manifest_json.get("filters"), dict) else {}
    live_members = _fetch_member_fingerprints_paged(
        db, project_id=summary.project_id, kb_id=filters.get("knowledge_base_id"),
        category=filters.get("category"), explicit_doc_ids=filters.get("explicit_doc_ids") or None,
    )
    return compute_scope_membership_digest(summary.scope_type, summary.scope_key, filters, live_members)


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
            cursor=manifest_json.get("cursor") if isinstance(manifest_json.get("cursor"), dict) else None,
            remaining_count=manifest_json.get("remaining_count"),
        )[1], ""
    if "manifest_version" not in manifest_json:
        doc_entries = [
            {"document_id": d.id, "document_version": d.current_version, "content_hash": d.content_hash,
             "sections": [{"section_id": s.id, "section_key": s.section_key, "projection_revision": s.projection_revision, "content_hash": s.content_hash} for s in sections_by_doc.get(d.id, [])]}
            for d in sorted(docs, key=lambda d: d.id)
        ]
        return canonical_hash({"scope_type": summary.scope_type, "scope_key": summary.scope_key, "documents": doc_entries}), ""
    return build_manifest_for_units(summary.scope_type, summary.scope_key, docs, sections_by_doc)[1], ""
