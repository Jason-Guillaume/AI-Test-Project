"""摘要执行纯内存快照与可复用子摘要加载器（从 manifest 拆出的轻量聚焦模块）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.execution.models import Job
from app.modules.knowledge.models import KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSection, KnowledgeSummary
from app.modules.knowledge.summaries.schemas import SummaryPayload
from app.modules.knowledge.summaries.visibility import is_summary_source_visible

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
    reused_doc_payloads: dict[int, SummaryPayload] = field(default_factory=dict)
    reused_children: list[dict[str, Any]] = field(default_factory=list)
    all_member_doc_ids: list[int] = field(default_factory=list)
    after_document_id: int | None = None


def load_active_sections(db: Session, project_id: int, doc: KnowledgeDocument) -> list[KnowledgeSection]:
    """加载文档当前版本下全部活跃阅读章节（按 ordinal 确定性排序）。"""
    stmt = (
        select(KnowledgeSection)
        .where(
            KnowledgeSection.project_id == project_id,
            KnowledgeSection.document_id == doc.id,
            KnowledgeSection.document_version == doc.current_version,
            KnowledgeSection.is_active.is_(True),
        )
        .order_by(KnowledgeSection.ordinal.asc(), KnowledgeSection.id.asc())
    )
    return list(db.scalars(stmt).all())


def load_reusable_document_payloads_with_meta(
    db: Session, project_id: int, docs: list[KnowledgeDocument]
) -> tuple[dict[int, SummaryPayload], list[str], list[dict[str, Any]]]:
    """加载可安全复用的当前文档摘要及精确修订绑定元数据，排除 rejected/stale/ambiguous_legacy。"""
    payload_by_doc: dict[int, SummaryPayload] = {}
    failed_units: list[str] = []
    reused_meta: list[dict[str, Any]] = []
    for d in docs:
        cur_sum = db.scalar(
            select(KnowledgeSummary).where(
                KnowledgeSummary.project_id == project_id,
                KnowledgeSummary.scope_type == "document",
                KnowledgeSummary.document_id == d.id,
                KnowledgeSummary.is_current.is_(True),
                KnowledgeSummary.generation_status.in_(("ready", "partial")),
            )
        )
        if (
            cur_sum is not None
            and cur_sum.summary_json
            and cur_sum.document_version == d.current_version
            and cur_sum.review_status not in _EXCLUDED_REUSE_REVIEW_STATUSES
            and str(cur_sum.verification_status or "") not in _EXCLUDED_REUSE_VERIFICATION_STATUSES
            and is_summary_source_visible(db, cur_sum, project_id)
        ):
            try:
                payload_by_doc[d.id] = SummaryPayload.model_validate(cur_sum.summary_json)
                reused_meta.append({
                    "summary_id": cur_sum.id, "revision_number": cur_sum.revision_number,
                    "scope_key": cur_sum.scope_key, "document_id": d.id,
                    "document_version": cur_sum.document_version, "projection_revision": cur_sum.projection_revision,
                    "review_status": cur_sum.review_status, "verification_status": cur_sum.verification_status,
                })
                continue
            except Exception:  # noqa: BLE001
                pass
        failed_units.append(f"document:{d.id}")
    return payload_by_doc, failed_units, reused_meta


def load_reusable_document_payloads(
    db: Session, project_id: int, docs: list[KnowledgeDocument]
) -> tuple[list[SummaryPayload], list[str]]:
    """向后兼容入口：加载可安全复用的当前文档摘要列表。"""
    payload_map, failed_units, _ = load_reusable_document_payloads_with_meta(db, project_id, docs)
    return [payload_map[d.id] for d in docs if d.id in payload_map], failed_units


def _load_prior_run_checkpoint_payloads(
    db: Session, project_id: int, root_job_id: int | None, target_doc_ids: set[int]
) -> dict[int, SummaryPayload]:
    """从同一 `root_job_id` 续跑链前置批次的检查点中回收已完成的文档级摘要载荷。"""
    if root_job_id is None or not target_doc_ids:
        return {}
    prior_jobs = list(
        db.scalars(
            select(Job)
            .where(
                Job.project_id == project_id,
                Job.job_type == "knowledge_summary",
                (Job.id == root_job_id) | (Job.root_job_id == root_job_id),
            )
            .order_by(Job.id.asc())
        ).all()
    )
    recovered: dict[int, SummaryPayload] = {}
    for job in prior_jobs:
        cps = (job.result_summary or {}).get("checkpoints")
        if not isinstance(cps, dict):
            continue
        for entry in cps.values():
            parts = entry.get("partitions") if isinstance(entry, dict) else None
            if not isinstance(parts, dict):
                continue
            for p_key, p_val in parts.items():
                if not str(p_key).startswith("document:"):
                    continue
                try:
                    did = int(str(p_key).split(":", 1)[1])
                except ValueError:
                    continue
                if did not in target_doc_ids:
                    continue
                raw = p_val.get("payload") if isinstance(p_val, dict) and isinstance(p_val.get("payload"), dict) else p_val
                if isinstance(raw, dict):
                    try:
                        recovered[did] = SummaryPayload.model_validate(raw)
                    except Exception:  # noqa: BLE001
                        continue
    return recovered


def _build_section_snaps(db: Session, row: KnowledgeSummary, doc: KnowledgeDocument) -> list[SectionSnap]:
    raw_secs = (
        [db.get(KnowledgeSection, row.section_id)]
        if (row.scope_type == "section" and row.section_id is not None)
        else load_active_sections(db, row.project_id, doc)
    )
    return [
        SectionSnap(
            id=s.id, document_id=s.document_id, document_version=s.document_version,
            projection_revision=s.projection_revision, section_key=s.section_key, title=s.title,
            ordinal=s.ordinal, heading_path=s.heading_path, page_start=s.page_start,
            normalized_text=s.normalized_text, blocks_json=list(s.blocks_json or []),
            source_content_hash=s.source_content_hash,
        )
        for s in raw_secs
        if s is not None
    ]


def build_task_snapshot(
    db: Session, row: KnowledgeSummary, allow_fallback: bool, *, root_job_id: int | None = None
) -> TaskSnap:
    """将数据库 ORM 对象拷贝为纯内存不可变快照（聚合任务同时回收前置续批的文档摘要）。"""
    manifest = row.source_manifest_json or {}
    doc_ids = [int(d["document_id"]) for d in (manifest.get("documents") or [])]
    docs = list(
        db.scalars(
            select(KnowledgeDocument)
            .where(KnowledgeDocument.id.in_(doc_ids), KnowledgeDocument.deleted_at.is_(None))
            .order_by(KnowledgeDocument.id.asc())
        ).all()
    )
    doc_snaps = [
        DocSnap(
            id=d.id, title=d.title, category=d.category, current_version=d.current_version,
            content_hash=d.content_hash, knowledge_base_id=d.knowledge_base_id,
        )
        for d in docs
    ]
    secs_map = {d.id: _build_section_snaps(db, row, d) for d in docs}
    all_member_ids = [
        int(m["document_id"])
        for m in (manifest.get("all_members") or [])
        if isinstance(m, dict) and m.get("document_id") is not None
    ] or [d.id for d in doc_snaps]
    cursor = manifest.get("cursor") if isinstance(manifest.get("cursor"), dict) else {}
    after_doc_id = cursor.get("after_document_id")

    reused_map: dict[int, SummaryPayload] = {}
    failed_units: list[str] = []
    reused_meta: list[dict[str, Any]] = []
    if row.scope_type in ("topic", "base"):
        # 先查本批次与前置批次文档在 DB 中可安全复用的当前文档摘要
        prior_ids = [mid for mid in all_member_ids if after_doc_id is not None and mid <= int(after_doc_id)]
        lookup_ids = list(dict.fromkeys([*prior_ids, *doc_ids]))
        lookup_docs = list(
            db.scalars(
                select(KnowledgeDocument)
                .where(KnowledgeDocument.id.in_(lookup_ids), KnowledgeDocument.deleted_at.is_(None))
                .order_by(KnowledgeDocument.id.asc())
            ).all()
        )
        reused_map, failed_units, reused_meta = load_reusable_document_payloads_with_meta(db, row.project_id, lookup_docs)
        missing_prior = {pid for pid in prior_ids if pid not in reused_map}
        if missing_prior and root_job_id is not None:
            prior_cp_map = _load_prior_run_checkpoint_payloads(db, row.project_id, root_job_id, missing_prior)
            reused_map.update(prior_cp_map)
            failed_units = [u for u in failed_units if u not in {f"document:{did}" for did in prior_cp_map}]

    total_auth = int(manifest.get("total_authorized") or len(all_member_ids) or len(doc_snaps))
    rem_cnt = (
        int(manifest["remaining_count"])
        if "remaining_count" in manifest and manifest["remaining_count"] is not None
        else max(0, total_auth - len(doc_snaps))
    )
    return TaskSnap(
        summary_id=row.id, project_id=row.project_id, scope_type=row.scope_type, scope_key=row.scope_key,
        scope_title=docs[0].title if len(docs) == 1 else row.scope_key, expected_manifest_hash=row.input_manifest_hash,
        allow_extractive_fallback=allow_fallback, docs=doc_snaps, sections_by_doc=secs_map,
        doc_payloads=[reused_map[did] for did in all_member_ids if did in reused_map],
        failed_doc_units=failed_units, category=docs[0].category if docs else "general",
        total_authorized=total_auth, remaining_count=rem_cnt, reused_doc_payloads=reused_map,
        reused_children=reused_meta, all_member_doc_ids=all_member_ids, after_document_id=after_doc_id,
    )
