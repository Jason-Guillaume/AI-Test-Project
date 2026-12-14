"""知识中心摘要来源可见性断言与软删除/恢复生命周期联动器（K03）。

职责边界：
- 统一判定单篇/章节摘要以及混合来源 `topic`/`base` 聚合摘要的底层文档与知识库是否全部活跃未软删；
- 任何包含已删除或已移出知识库文档的聚合摘要均被排除出正常读面；
- 在文档软删除同一事务内退役受影响的文档/章节摘要及依赖聚合摘要；
- 在文档从回收站恢复同一事务内强制标记摘要为待重校验，严禁盲目重新激活旧摘要。
"""
from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSummary

_AGGREGATE_SCOPES = frozenset({"topic", "base"})
_SINGLE_DOC_SCOPES = frozenset({"section", "document"})


def _extract_manifest_only_doc_ids(summary: KnowledgeSummary) -> list[int]:
    """仅从 `source_manifest_json.documents` 提取成员文档 ID 列表。"""
    manifest = summary.source_manifest_json or {}
    raw_docs = manifest.get("documents") if isinstance(manifest, dict) else None
    if not isinstance(raw_docs, list):
        return []
    result: list[int] = []
    seen: set[int] = set()
    for item in raw_docs:
        if not isinstance(item, dict) or item.get("document_id") is None:
            continue
        doc_id = int(item["document_id"])
        if doc_id not in seen:
            seen.add(doc_id)
            result.append(doc_id)
    return result


def extract_manifest_document_ids(summary: KnowledgeSummary) -> list[int]:
    """提取摘要关联的全部源文档 ID（优先 `source_manifest_json`，补充 `document_id`）。"""
    doc_ids = _extract_manifest_only_doc_ids(summary)
    if summary.document_id is not None and int(summary.document_id) not in doc_ids:
        doc_ids.append(int(summary.document_id))
    return doc_ids


def _load_visibility_maps(
    db: Session,
    project_id: int,
    summaries: Sequence[KnowledgeSummary],
) -> tuple[dict[int, int | None], set[int]]:
    """批量加载摘要关联文档与知识库的活跃状态，避免 N+1 查询。"""
    needed_doc_ids: set[int] = set()
    needed_kb_ids: set[int] = set()
    for summary in summaries:
        if summary.project_id != project_id:
            continue
        if summary.knowledge_base_id is not None:
            needed_kb_ids.add(int(summary.knowledge_base_id))
        needed_doc_ids.update(extract_manifest_document_ids(summary))

    active_doc_kb_map: dict[int, int | None] = {}
    if needed_doc_ids:
        doc_rows = db.execute(
            select(KnowledgeDocument.id, KnowledgeDocument.knowledge_base_id).where(
                KnowledgeDocument.project_id == project_id,
                KnowledgeDocument.id.in_(needed_doc_ids),
                KnowledgeDocument.deleted_at.is_(None),
            )
        ).all()
        for doc_id, kb_id in doc_rows:
            active_doc_kb_map[int(doc_id)] = int(kb_id) if kb_id is not None else None
            if kb_id is not None:
                needed_kb_ids.add(int(kb_id))

    active_kb_ids: set[int] = set()
    if needed_kb_ids:
        kb_rows = db.scalars(
            select(KnowledgeBase.id).where(
                KnowledgeBase.project_id == project_id,
                KnowledgeBase.id.in_(needed_kb_ids),
                KnowledgeBase.deleted_at.is_(None),
            )
        ).all()
        active_kb_ids = {int(kb_id) for kb_id in kb_rows}

    return active_doc_kb_map, active_kb_ids


def _evaluate_summary_visibility(
    summary: KnowledgeSummary,
    project_id: int,
    active_doc_kb_map: dict[int, int | None],
    active_kb_ids: set[int],
) -> bool:
    if summary.project_id != project_id:
        return False
    if summary.knowledge_base_id is not None and int(summary.knowledge_base_id) not in active_kb_ids:
        return False

    if summary.scope_type in _SINGLE_DOC_SCOPES:
        doc_ids = extract_manifest_document_ids(summary)
        if not doc_ids:
            return False
        for doc_id in doc_ids:
            if doc_id not in active_doc_kb_map:
                return False
            doc_kb_id = active_doc_kb_map[doc_id]
            if doc_kb_id is not None and doc_kb_id not in active_kb_ids:
                return False
        return True

    if summary.scope_type in _AGGREGATE_SCOPES:
        member_doc_ids = _extract_manifest_only_doc_ids(summary)
        if not member_doc_ids:
            return summary.knowledge_base_id is not None and int(summary.knowledge_base_id) in active_kb_ids
        for doc_id in member_doc_ids:
            if doc_id not in active_doc_kb_map:
                return False
            doc_kb_id = active_doc_kb_map[doc_id]
            if doc_kb_id is not None and doc_kb_id not in active_kb_ids:
                return False
            if (
                summary.scope_type == "base"
                and summary.knowledge_base_id is not None
                and doc_kb_id != int(summary.knowledge_base_id)
            ):
                return False
        return True

    return False


def is_summary_source_visible(db: Session, summary: KnowledgeSummary, project_id: int) -> bool:
    """判定单条摘要的底层来源文档与知识库是否全部活跃可见（fail-closed）。"""
    active_doc_kb_map, active_kb_ids = _load_visibility_maps(db, project_id, [summary])
    return _evaluate_summary_visibility(summary, project_id, active_doc_kb_map, active_kb_ids)


def filter_visible_summaries(
    db: Session,
    project_id: int,
    summaries: Sequence[KnowledgeSummary],
) -> list[KnowledgeSummary]:
    """批量过滤出底层来源全部活跃可见的摘要列表，保持原始顺序。"""
    if not summaries:
        return []
    active_doc_kb_map, active_kb_ids = _load_visibility_maps(db, project_id, summaries)
    return [
        s
        for s in summaries
        if _evaluate_summary_visibility(s, project_id, active_doc_kb_map, active_kb_ids)
    ]


def _collect_summaries_referencing_documents(
    db: Session,
    project_id: int,
    doc_id_set: set[int],
) -> list[KnowledgeSummary]:
    """查询直接归属或通过 `source_manifest_json` 引用目标文档集合的全部摘要。"""
    direct_rows = list(
        db.scalars(
            select(KnowledgeSummary).where(
                KnowledgeSummary.project_id == project_id,
                KnowledgeSummary.document_id.in_(doc_id_set),
            )
        ).all()
    )
    agg_rows = list(
        db.scalars(
            select(KnowledgeSummary).where(
                KnowledgeSummary.project_id == project_id,
                KnowledgeSummary.scope_type.in_(tuple(_AGGREGATE_SCOPES)),
            )
        ).all()
    )
    matched: list[KnowledgeSummary] = []
    seen_ids: set[int] = set()
    for row in direct_rows:
        seen_ids.add(row.id)
        matched.append(row)
    for row in agg_rows:
        if row.id in seen_ids:
            continue
        member_ids = set(_extract_manifest_only_doc_ids(row))
        if member_ids & doc_id_set:
            seen_ids.add(row.id)
            matched.append(row)
    return matched


def retire_summaries_for_documents(
    db: Session,
    project_id: int,
    document_ids: Sequence[int],
    reason: str = "来源文档已删除",
) -> int:
    """在同一事务内退役受删除文档影响的文档/章节摘要及混合来源聚合摘要。"""
    doc_id_set = {int(i) for i in document_ids}
    if not doc_id_set:
        return 0

    rows = _collect_summaries_referencing_documents(db, project_id, doc_id_set)
    retired_count = 0
    clipped_reason = reason[:200]
    for row in rows:
        if row.is_current or row.generation_status != "stale":
            row.is_current = False
            row.generation_status = "stale"
            row.stale_reason = clipped_reason
            retired_count += 1
    if retired_count > 0:
        db.flush()
    return retired_count


def revalidate_restored_document_summaries(
    db: Session,
    project_id: int,
    document_ids: Sequence[int],
    reason: str = "来源文档已从回收站恢复，摘要需重新校验后启用",
) -> int:
    """在文档恢复同一事务内将关联摘要锁定为 stale 且非 current，防止未经复核盲目复用。"""
    doc_id_set = {int(i) for i in document_ids}
    if not doc_id_set:
        return 0

    rows = _collect_summaries_referencing_documents(db, project_id, doc_id_set)
    updated_count = 0
    clipped_reason = reason[:200]
    for row in rows:
        if row.is_current or row.generation_status != "stale" or row.stale_reason != clipped_reason:
            row.is_current = False
            row.generation_status = "stale"
            row.stale_reason = clipped_reason
            updated_count += 1
    if updated_count > 0:
        db.flush()
    return updated_count
