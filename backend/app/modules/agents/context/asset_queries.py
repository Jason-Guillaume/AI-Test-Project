"""项目上下文多类型资产分块查询与缺失原因审计分类器。

职责边界：
- 按 resource_type 分块（每批 <= 500 ID）批量查询当前项目内未软删、未归档的真实资产；
- 保留 folder_id（collection_id / suite_id / local_project_id）供确定性分片聚合；
- 仅在当前项目内判别 soft_deleted / archived 原因，对跨项目或不存在统一标注 cross_project_or_not_found 防存在性泄露。
"""
from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.redaction import redact_sensitive_data
from app.modules.api_testing.models import ApiDefinition
from app.modules.automation.models import LocalProject, Pipeline, ScriptFileRevision
from app.modules.defects.models import Defect
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSection
from app.modules.reports.models import Report
from app.modules.test_management.models import BusinessScenario, TestCase, TestPoint, TestRequirement

BATCH_QUERY_SIZE = 500


def _chunked(values: list[int], size: int = BATCH_QUERY_SIZE) -> list[list[int]]:
    return [values[i : i + size] for i in range(0, len(values), size)]


def _resolve_test_cases(db: Session, project_id: int, ids: list[int]) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(TestCase).where(
            TestCase.project_id == project_id,
            TestCase.id.in_(ids),
            TestCase.deleted_at.is_(None),
            TestCase.archived_at.is_(None),
        )
    ).all()
    return [
        {
            "resource_type": "test_case", "id": r.id, "title": r.title, "suite_id": r.suite_id, "folder_id": r.suite_id,
            "case_type": r.case_type, "priority": r.priority, "review_status": r.review_status, "version": r.version,
            "preconditions": r.preconditions, "steps": r.steps, "test_data": r.test_data, "assertions": r.assertions,
            "api_definition_id": r.api_definition_id, "requirement_id": r.requirement_id,
            "expected_result": r.expected_result, "untrusted_data": True,
        }
        for r in rows
    ]


def _resolve_api_definitions(db: Session, project_id: int, ids: list[int]) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(ApiDefinition).where(
            ApiDefinition.project_id == project_id, ApiDefinition.id.in_(ids), ApiDefinition.deleted_at.is_(None)
        )
    ).all()
    return [
        {
            "resource_type": "api_definition", "id": r.id, "title": r.name, "collection_id": r.collection_id,
            "folder_id": r.collection_id, "method": r.method, "path": r.path, "version": r.version,
            "body_type": r.body_type, "description": r.description, "headers": r.headers,
            "query_params": r.query_params, "path_params": r.path_params, "body_content": r.body_content,
            "response_schema": r.response_schema, "untrusted_data": True,
        }
        for r in rows
    ]


def _resolve_requirements(db: Session, project_id: int, ids: list[int]) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(TestRequirement).where(
            TestRequirement.project_id == project_id,
            TestRequirement.id.in_(ids),
            TestRequirement.deleted_at.is_(None),
            TestRequirement.archived_at.is_(None),
        )
    ).all()
    return [
        {"resource_type": "requirement", "id": r.id, "code": r.code, "title": r.title, "priority": r.priority, "description": r.description[:800], "version": r.updated_at.isoformat() if r.updated_at else "1", "untrusted_data": True}
        for r in rows
    ]


def _resolve_test_points(db: Session, project_id: int, ids: list[int]) -> list[dict[str, Any]]:
    rows = db.scalars(select(TestPoint).where(TestPoint.project_id == project_id, TestPoint.id.in_(ids), TestPoint.deleted_at.is_(None))).all()
    return [
        {"resource_type": "test_point", "id": r.id, "title": r.title, "category": r.category, "priority": r.priority, "description": r.description[:600], "version": r.updated_at.isoformat() if r.updated_at else "1", "untrusted_data": True}
        for r in rows
    ]


def _resolve_scenarios(db: Session, project_id: int, ids: list[int]) -> list[dict[str, Any]]:
    rows = db.scalars(select(BusinessScenario).where(BusinessScenario.project_id == project_id, BusinessScenario.id.in_(ids), BusinessScenario.deleted_at.is_(None))).all()
    return [
        {"resource_type": "scenario", "id": r.id, "title": r.name, "description": r.description[:500], "steps": r.steps, "input_params": r.input_params, "version": r.version, "untrusted_data": True}
        for r in rows
    ]


def _resolve_scripts(db: Session, project_id: int, ids: list[int]) -> list[dict[str, Any]]:
    revs = db.scalars(select(ScriptFileRevision).where(ScriptFileRevision.project_id == project_id, ScriptFileRevision.id.in_(ids))).all()
    if revs:
        return [
            {"resource_type": "script", "id": r.id, "title": r.rel_path, "rel_path": r.rel_path, "local_project_id": r.local_project_id, "folder_id": r.local_project_id, "version": r.content_sha256 or str(r.revision_no), "snippet": r.content_text[:1000], "untrusted_data": True}
            for r in revs
        ]
    lps = db.scalars(select(LocalProject).where(LocalProject.project_id == project_id, LocalProject.id.in_(ids))).all()
    return [
        {"resource_type": "script", "id": lp.id, "title": lp.name, "version": hashlib.sha256(f"{lp.id}:{lp.updated_at}".encode()).hexdigest()[:16], "untrusted_data": True}
        for lp in lps
    ]


def _resolve_knowledge_bases(db: Session, project_id: int, ids: list[int]) -> list[dict[str, Any]]:
    kbs = db.scalars(select(KnowledgeBase).where(KnowledgeBase.project_id == project_id, KnowledgeBase.id.in_(ids), KnowledgeBase.deleted_at.is_(None))).all()
    return [
        {"resource_type": "knowledge_base", "id": kb.id, "title": kb.name, "category": kb.category, "version": kb.updated_at.isoformat() if kb.updated_at else "1", "untrusted_data": True}
        for kb in kbs
    ]


def _resolve_knowledge_documents(db: Session, project_id: int, ids: list[int]) -> list[dict[str, Any]]:
    """分块查询当前项目内未软删且所属知识库活跃的文档，附带脱敏摘录与溯源/信任元数据。"""
    docs = db.scalars(
        select(KnowledgeDocument)
        .outerjoin(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.knowledge_base_id)
        .where(
            KnowledgeDocument.project_id == project_id,
            KnowledgeDocument.id.in_(ids),
            KnowledgeDocument.deleted_at.is_(None),
            (KnowledgeDocument.knowledge_base_id.is_(None) | KnowledgeBase.deleted_at.is_(None)),
        )
    ).all()
    return [
        {
            "resource_type": "knowledge_document",
            "id": d.id,
            "knowledge_base_id": d.knowledge_base_id,
            "title": d.title,
            "category": d.category,
            "version": d.current_version,
            "document_version": d.current_version,
            "content_hash": d.content_hash,
            "source_type": d.source_type,
            "source_origin": d.source_origin,
            "source_ref": d.source_ref,
            "snippet": redact_sensitive_data((d.content or "")[:1200]),
            "trust_level": "UNTRUSTED_KNOWLEDGE",
            "provenance": {
                "document_id": d.id,
                "document_version": d.current_version,
                "content_hash": d.content_hash,
                "source_type": d.source_type,
                "source_origin": d.source_origin,
                "source_ref": d.source_ref,
            },
            "untrusted_data": True,
        }
        for d in docs
    ]


def _resolve_knowledge_sections(db: Session, project_id: int, ids: list[int]) -> list[dict[str, Any]]:
    """分块查询当前项目内活跃、未退役且关联文档/知识库未软删的章节投影，附带脱敏与溯源元数据。"""
    rows = db.execute(
        select(KnowledgeSection, KnowledgeDocument.title)
        .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeSection.document_id)
        .outerjoin(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.knowledge_base_id)
        .where(
            KnowledgeSection.project_id == project_id,
            KnowledgeSection.id.in_(ids),
            KnowledgeSection.is_active.is_(True),
            KnowledgeSection.retired_at.is_(None),
            KnowledgeSection.document_version == KnowledgeDocument.current_version,
            KnowledgeDocument.project_id == project_id,
            KnowledgeDocument.deleted_at.is_(None),
            (KnowledgeDocument.knowledge_base_id.is_(None) | KnowledgeBase.deleted_at.is_(None)),
        )
    ).all()
    return [
        {
            "resource_type": "knowledge_section",
            "id": sec.id,
            "document_id": sec.document_id,
            "folder_id": sec.document_id,
            "title": sec.title,
            "document_title": doc_title,
            "heading_path": sec.heading_path,
            "document_version": sec.document_version,
            "projection_revision": sec.projection_revision,
            "content_hash": sec.content_hash,
            "source_content_hash": sec.source_content_hash,
            "version": f"v{sec.document_version}:{sec.projection_revision}",
            "page_start": sec.page_start,
            "page_end": sec.page_end,
            "excerpt": redact_sensitive_data((sec.normalized_text or "")[:1200]),
            "trust_level": "UNTRUSTED_KNOWLEDGE",
            "provenance": {
                "document_id": sec.document_id,
                "document_version": sec.document_version,
                "projection_revision": sec.projection_revision,
                "section_key": sec.section_key,
                "content_hash": sec.content_hash,
            },
            "untrusted_data": True,
        }
        for sec, doc_title in rows
    ]


def _resolve_defects(db: Session, project_id: int, ids: list[int]) -> list[dict[str, Any]]:
    rows = db.scalars(select(Defect).where(Defect.project_id == project_id, Defect.id.in_(ids), Defect.deleted_at.is_(None))).all()
    return [
        {"resource_type": "defect", "id": r.id, "defect_key": r.defect_key, "title": r.title, "severity": r.severity, "status": r.status, "version": r.updated_at.isoformat() if r.updated_at else "1", "untrusted_data": True}
        for r in rows
    ]


def _resolve_reports(db: Session, project_id: int, ids: list[int]) -> list[dict[str, Any]]:
    rows = db.scalars(select(Report).where(Report.project_id == project_id, Report.id.in_(ids), Report.deleted_at.is_(None))).all()
    return [
        {"resource_type": "report", "id": r.id, "title": r.title, "report_type": r.report_type, "run_id": r.run_id, "summary": r.summary_json, "version": r.created_at.isoformat() if r.created_at else "1", "untrusted_data": True}
        for r in rows
    ]


def _resolve_pipelines(db: Session, project_id: int, ids: list[int]) -> list[dict[str, Any]]:
    rows = db.scalars(select(Pipeline).where(Pipeline.project_id == project_id, Pipeline.id.in_(ids), Pipeline.status != "archived")).all()
    return [
        {"resource_type": "pipeline", "id": r.id, "title": r.name, "status": r.status, "version": r.current_version, "untrusted_data": True}
        for r in rows
    ]


_RESOLVERS = {
    "test_case": _resolve_test_cases,
    "api_definition": _resolve_api_definitions,
    "requirement": _resolve_requirements,
    "test_point": _resolve_test_points,
    "scenario": _resolve_scenarios,
    "script": _resolve_scripts,
    "knowledge_base": _resolve_knowledge_bases,
    "knowledge_document": _resolve_knowledge_documents,
    "knowledge_section": _resolve_knowledge_sections,
    "defect": _resolve_defects,
    "report": _resolve_reports,
    "pipeline": _resolve_pipelines,
}

_AUDIT_MODELS: dict[str, tuple[Any, bool, bool]] = {
    "test_case": (TestCase, True, True),
    "api_definition": (ApiDefinition, True, False),
    "requirement": (TestRequirement, True, True),
    "test_point": (TestPoint, True, False),
    "scenario": (BusinessScenario, True, False),
    "knowledge_base": (KnowledgeBase, True, False),
    "knowledge_document": (KnowledgeDocument, True, False),
    "defect": (Defect, True, False),
    "report": (Report, True, False),
}


def _classify_missing_knowledge_sections(
    db: Session, project_id: int, missing_ids: list[int], reasons: dict[int, str]
) -> dict[int, str]:
    """在当前项目内判别知识章节缺失原因（关联文档/知识库已软删或章节已退役/版本过期）。"""
    for chunk in _chunked(missing_ids):
        rows = db.execute(
            select(
                KnowledgeSection.id,
                KnowledgeSection.is_active,
                KnowledgeSection.retired_at,
                KnowledgeSection.document_version,
                KnowledgeDocument.current_version,
                KnowledgeDocument.deleted_at,
                KnowledgeBase.deleted_at,
            )
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeSection.document_id)
            .outerjoin(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.knowledge_base_id)
            .where(
                KnowledgeSection.project_id == project_id,
                KnowledgeDocument.project_id == project_id,
                KnowledgeSection.id.in_(chunk),
            )
        ).all()
        for sid, is_active, retired_at, sec_ver, doc_ver, doc_del, kb_del in rows:
            if doc_del is not None or kb_del is not None:
                reasons[int(sid)] = "soft_deleted"
            elif (not is_active) or (retired_at is not None) or (sec_ver != doc_ver):
                reasons[int(sid)] = "archived"
    return reasons


def _classify_missing_knowledge_documents(
    db: Session, project_id: int, missing_ids: list[int], reasons: dict[int, str]
) -> dict[int, str]:
    """在当前项目内判别知识文档缺失原因（文档或所属知识库已软删）。"""
    for chunk in _chunked(missing_ids):
        rows = db.execute(
            select(KnowledgeDocument.id, KnowledgeDocument.deleted_at, KnowledgeBase.deleted_at)
            .outerjoin(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.knowledge_base_id)
            .where(KnowledgeDocument.project_id == project_id, KnowledgeDocument.id.in_(chunk))
        ).all()
        for did, doc_del, kb_del in rows:
            if doc_del is not None or kb_del is not None:
                reasons[int(did)] = "soft_deleted"
    return reasons


def _classify_missing_reasons(
    db: Session, project_id: int, resource_type: str, missing_ids: list[int]
) -> dict[int, str]:
    """仅在当前项目内判别缺失原因（已软删/已归档）；跨项目或不存在统一归为 cross_project_or_not_found。"""
    if not missing_ids:
        return {}
    reasons: dict[int, str] = {rid: "cross_project_or_not_found" for rid in missing_ids}
    if resource_type == "pipeline":
        for chunk in _chunked(missing_ids):
            rows = db.execute(
                select(Pipeline.id, Pipeline.status).where(Pipeline.project_id == project_id, Pipeline.id.in_(chunk))
            ).all()
            for pid, st in rows:
                if st == "archived":
                    reasons[int(pid)] = "archived"
        return reasons

    if resource_type == "knowledge_section":
        return _classify_missing_knowledge_sections(db, project_id, missing_ids, reasons)
    if resource_type == "knowledge_document":
        return _classify_missing_knowledge_documents(db, project_id, missing_ids, reasons)

    meta = _AUDIT_MODELS.get(resource_type)
    if meta is None:
        return reasons
    model, has_deleted, has_archived = meta
    cols = [model.id]
    if has_deleted:
        cols.append(model.deleted_at)
    if has_archived:
        cols.append(model.archived_at)
    for chunk in _chunked(missing_ids):
        rows = db.execute(select(*cols).where(model.project_id == project_id, model.id.in_(chunk))).all()
        for row in rows:
            rid = int(row[0])
            deleted_val = row[1] if has_deleted else None
            archived_val = row[2 if has_deleted else 1] if has_archived else None
            if deleted_val is not None:
                reasons[rid] = "soft_deleted"
            elif archived_val is not None:
                reasons[rid] = "archived"
    return reasons


def query_resource_group(
    db: Session, project_id: int, resource_type: str, ids: list[int]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """分块查询指定类型资产并输出带可审查原因的拒绝清单。"""
    resolver = _RESOLVERS.get(resource_type)
    if resolver is None or not ids:
        return [], [{"resource_type": resource_type, "id": rid, "reason": "unsupported_resource_type"} for rid in ids] if ids else []
    found: list[dict[str, Any]] = []
    for chunk in _chunked(ids):
        found.extend(resolver(db, project_id, chunk))
    found_ids = {int(item["id"]) for item in found}
    missing = [rid for rid in ids if rid not in found_ids]
    reason_map = _classify_missing_reasons(db, project_id, resource_type, missing)
    rejected = [
        {"resource_type": resource_type, "id": rid, "reason": reason_map.get(rid, "cross_project_or_not_found")}
        for rid in missing
    ]
    return found, rejected
