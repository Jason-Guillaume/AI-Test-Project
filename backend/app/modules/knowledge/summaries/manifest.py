"""摘要范围解析、不可变输入清单哈希计算与纯内存任务快照构造器。"""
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

DEFAULT_MAX_BATCH_DOCUMENTS = 20
HARD_MAX_BATCH_DOCUMENTS = 50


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


def canonical_hash(obj: Any) -> str:
    """计算规范化 JSON 的确定性 SHA-256 哈希。"""
    encoded = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def load_active_sections(db: Session, project_id: int, doc: KnowledgeDocument) -> list[KnowledgeSection]:
    """加载文档当前版本下全部活跃阅读章节（按 ordinal 确定性排序）。"""
    return list(
        db.scalars(
            select(KnowledgeSection)
            .where(
                KnowledgeSection.project_id == project_id,
                KnowledgeSection.document_id == doc.id,
                KnowledgeSection.document_version == doc.current_version,
                KnowledgeSection.is_active.is_(True),
            )
            .order_by(KnowledgeSection.ordinal.asc(), KnowledgeSection.id.asc())
        ).all()
    )


def build_manifest_for_units(
    scope_type: str,
    scope_key: str,
    docs: list[KnowledgeDocument],
    sections_by_doc: dict[int, list[KnowledgeSection]],
) -> tuple[dict[str, Any], str]:
    """构造不可变输入清单与 SHA-256 摘要（用于幂等键与 CAS 围栏校验）。"""
    doc_entries = []
    for doc in sorted(docs, key=lambda d: d.id):
        secs = sections_by_doc.get(doc.id, [])
        doc_entries.append(
            {
                "document_id": doc.id,
                "document_version": doc.current_version,
                "content_hash": doc.content_hash,
                "sections": [
                    {
                        "section_id": s.id,
                        "section_key": s.section_key,
                        "projection_revision": s.projection_revision,
                        "content_hash": s.content_hash,
                    }
                    for s in secs
                ],
            }
        )
    manifest = {"scope_type": scope_type, "scope_key": scope_key, "documents": doc_entries}
    return manifest, canonical_hash(manifest)


def _resolve_kb_if_specified(db: Session, project_id: int, kb_id: int | None) -> KnowledgeBase | None:
    if kb_id is None:
        return None
    kb = db.scalar(
        select(KnowledgeBase).where(
            KnowledgeBase.id == kb_id,
            KnowledgeBase.project_id == project_id,
            KnowledgeBase.deleted_at.is_(None),
        )
    )
    if kb is None:
        raise AppError(404, "KB_NOT_FOUND", f"知识库 #{kb_id} 不存在或已删除")
    return kb


def _resolve_section_scope(
    db: Session,
    project_id: int,
    req: SummaryJobPreviewRequest,
    kb: KnowledgeBase | None,
) -> tuple[str, KnowledgeBase | None, list[KnowledgeDocument], dict[int, list[KnowledgeSection]], int]:
    if req.section_id is None:
        raise AppError(422, "SECTION_ID_REQUIRED", "章节级摘要必须指定 section_id")
    sec = db.scalar(
        select(KnowledgeSection).where(
            KnowledgeSection.id == req.section_id,
            KnowledgeSection.project_id == project_id,
            KnowledgeSection.is_active.is_(True),
        )
    )
    if sec is None:
        raise AppError(404, "SECTION_NOT_FOUND", f"活跃章节 #{req.section_id} 不存在")
    doc = db.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == sec.document_id,
            KnowledgeDocument.project_id == project_id,
            KnowledgeDocument.deleted_at.is_(None),
        )
    )
    if doc is None:
        raise AppError(404, "DOCUMENT_NOT_FOUND", "所属文档不存在或已删除")
    resolved_kb = kb or (db.get(KnowledgeBase, doc.knowledge_base_id) if doc.knowledge_base_id else None)
    return f"doc:{doc.id}:v{doc.current_version}:sec:{sec.id}", resolved_kb, [doc], {doc.id: [sec]}, 0


def _build_multi_doc_scope_key(
    req: SummaryJobPreviewRequest,
    kb: KnowledgeBase | None,
    docs: list[KnowledgeDocument],
) -> str:
    if req.scope_type == "document":
        return f"doc:{docs[0].id}:v{docs[0].current_version}" if len(docs) == 1 else f"batch:{len(docs)}"
    if req.scope_type == "topic":
        topic_slug = (req.topic_key or req.category or "general").strip()
        return f"topic:{kb.id if kb else 'all'}:{topic_slug}"
    return f"base:{kb.id if kb else 0}"


def resolve_scope_units(
    db: Session,
    project_id: int,
    req: SummaryJobPreviewRequest,
) -> tuple[str, KnowledgeBase | None, list[KnowledgeDocument], dict[int, list[KnowledgeSection]], int]:
    """解析授权范围内的文档与活跃章节，并严格执行批量上限截断。"""
    cap = max(1, min(int(req.max_batch_documents or DEFAULT_MAX_BATCH_DOCUMENTS), HARD_MAX_BATCH_DOCUMENTS))
    kb = _resolve_kb_if_specified(db, project_id, req.knowledge_base_id)
    if req.scope_type == "section":
        return _resolve_section_scope(db, project_id, req, kb)

    stmt = select(KnowledgeDocument).where(
        KnowledgeDocument.project_id == project_id,
        KnowledgeDocument.deleted_at.is_(None),
    )
    if req.scope_type == "document":
        doc_ids = list(dict.fromkeys(([req.document_id] if req.document_id is not None else []) + list(req.document_ids)))
        if not doc_ids:
            raise AppError(422, "DOCUMENT_ID_REQUIRED", "文档级摘要必须指定 document_id 或 document_ids")
        stmt = stmt.where(KnowledgeDocument.id.in_(doc_ids))
    elif req.scope_type == "topic":
        if kb is not None:
            stmt = stmt.where(KnowledgeDocument.knowledge_base_id == kb.id)
        if req.category:
            stmt = stmt.where(KnowledgeDocument.category == req.category)
    elif req.scope_type == "base":
        if kb is None:
            raise AppError(422, "KB_ID_REQUIRED", "知识库级摘要必须指定 knowledge_base_id")
        stmt = stmt.where(KnowledgeDocument.knowledge_base_id == kb.id)

    matched = list(db.scalars(stmt.order_by(KnowledgeDocument.id.asc())).all())
    if not matched:
        raise AppError(404, "SUMMARY_SCOPE_EMPTY", "当前范围内没有可用的未删除文档")
    truncated = max(0, len(matched) - cap)
    docs = matched[:cap]
    if kb is None and len(docs) == 1 and docs[0].knowledge_base_id is not None:
        kb = db.get(KnowledgeBase, docs[0].knowledge_base_id)
    sections_by_doc = {doc.id: load_active_sections(db, project_id, doc) for doc in docs}
    scope_key = _build_multi_doc_scope_key(req, kb, docs)
    return scope_key, kb, docs, sections_by_doc, truncated


def compute_live_manifest_hash(db: Session, summary: KnowledgeSummary) -> tuple[str | None, str]:
    """根据当前数据库状态重新计算源文档清单哈希，用于执行前与 CAS 围栏校验。"""
    raw_docs = (summary.source_manifest_json or {}).get("documents") or []
    doc_ids = [int(item["document_id"]) for item in raw_docs if isinstance(item, dict) and "document_id" in item]
    if not doc_ids:
        return None, "摘要输入清单为空"
    docs = list(
        db.scalars(
            select(KnowledgeDocument).where(
                KnowledgeDocument.project_id == summary.project_id,
                KnowledgeDocument.id.in_(doc_ids),
                KnowledgeDocument.deleted_at.is_(None),
            )
        ).all()
    )
    if len(docs) != len(set(doc_ids)):
        return None, "源文档已被删除或移出当前项目"

    sections_by_doc: dict[int, list[KnowledgeSection]] = {}
    for doc in docs:
        if summary.scope_type == "section" and summary.section_id is not None:
            sec = db.scalar(
                select(KnowledgeSection).where(
                    KnowledgeSection.id == summary.section_id,
                    KnowledgeSection.document_id == doc.id,
                    KnowledgeSection.document_version == doc.current_version,
                    KnowledgeSection.is_active.is_(True),
                )
            )
            if sec is None:
                return None, "目标章节投影已失效或文档版本已更新"
            sections_by_doc[doc.id] = [sec]
        else:
            sections_by_doc[doc.id] = load_active_sections(db, summary.project_id, doc)

    _, live_hash = build_manifest_for_units(summary.scope_type, summary.scope_key, docs, sections_by_doc)
    return live_hash, ""


def _load_existing_doc_payloads(
    db: Session,
    project_id: int,
    docs: list[KnowledgeDocument],
) -> tuple[list[SummaryPayload], list[str]]:
    doc_payloads: list[SummaryPayload] = []
    failed_doc_units: list[str] = []
    for d in docs:
        cur_doc_sum = db.scalar(
            select(KnowledgeSummary).where(
                KnowledgeSummary.project_id == project_id,
                KnowledgeSummary.scope_type == "document",
                KnowledgeSummary.document_id == d.id,
                KnowledgeSummary.is_current.is_(True),
                KnowledgeSummary.generation_status.in_(("ready", "partial")),
            )
        )
        if cur_doc_sum is not None and cur_doc_sum.summary_json:
            try:
                doc_payloads.append(SummaryPayload.model_validate(cur_doc_sum.summary_json))
                continue
            except Exception:  # noqa: BLE001
                pass
        failed_doc_units.append(f"document:{d.id}")
    return doc_payloads, failed_doc_units


def build_task_snapshot(db: Session, row: KnowledgeSummary, allow_fallback: bool) -> TaskSnap:
    """将数据库 ORM 对象拷贝为纯内存不可变快照，以便在外部模型调用前关闭 DB 事务。"""
    doc_ids = [int(d["document_id"]) for d in ((row.source_manifest_json or {}).get("documents") or [])]
    docs = list(
        db.scalars(
            select(KnowledgeDocument)
            .where(KnowledgeDocument.id.in_(doc_ids), KnowledgeDocument.deleted_at.is_(None))
            .order_by(KnowledgeDocument.id.asc())
        ).all()
    )
    doc_snaps = [
        DocSnap(
            id=d.id,
            title=d.title,
            category=d.category,
            current_version=d.current_version,
            content_hash=d.content_hash,
            knowledge_base_id=d.knowledge_base_id,
        )
        for d in docs
    ]
    secs_map: dict[int, list[SectionSnap]] = {}
    for d in docs:
        raw_secs = (
            [db.get(KnowledgeSection, row.section_id)]
            if row.scope_type == "section" and row.section_id is not None
            else load_active_sections(db, row.project_id, d)
        )
        secs_map[d.id] = [
            SectionSnap(
                id=s.id,
                document_id=s.document_id,
                document_version=s.document_version,
                projection_revision=s.projection_revision,
                section_key=s.section_key,
                title=s.title,
                ordinal=s.ordinal,
                heading_path=s.heading_path,
                page_start=s.page_start,
                normalized_text=s.normalized_text,
                blocks_json=list(s.blocks_json or []),
                source_content_hash=s.source_content_hash,
            )
            for s in raw_secs
            if s is not None
        ]

    doc_payloads: list[SummaryPayload] = []
    failed_doc_units: list[str] = []
    if row.scope_type in ("topic", "base"):
        doc_payloads, failed_doc_units = _load_existing_doc_payloads(db, row.project_id, docs)

    return TaskSnap(
        summary_id=row.id,
        project_id=row.project_id,
        scope_type=row.scope_type,
        scope_key=row.scope_key,
        scope_title=docs[0].title if len(docs) == 1 else row.scope_key,
        expected_manifest_hash=row.input_manifest_hash,
        allow_extractive_fallback=allow_fallback,
        docs=doc_snaps,
        sections_by_doc=secs_map,
        doc_payloads=doc_payloads,
        failed_doc_units=failed_doc_units,
        category=docs[0].category if docs else "general",
    )
