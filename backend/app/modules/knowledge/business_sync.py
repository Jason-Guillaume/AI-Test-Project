"""项目业务知识授权同步（仅通过各业务模块公开 Service 接口拉取可索引文本）。"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.api_testing.service import ApiTestingService
from app.modules.defects.defect_service import DefectService
from app.modules.execution.service import ExecutionService
from app.modules.knowledge.chunking import compute_content_hash
from app.modules.knowledge.indexing import index_document_pipeline
from app.modules.knowledge.kb_ops import resolve_kb
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument, KnowledgeDocumentVersion
from app.modules.knowledge.schemas import (
    BUSINESS_ASSET_TYPES,
    BusinessAssetSyncOut,
    BusinessAssetSyncRequest,
)
from app.modules.knowledge.summaries.auto_scheduler import (
    record_auto_summary_intent,
    schedule_auto_summary_after_commit,
)
from app.modules.knowledge.summaries.engine import (
    mark_aggregate_summaries_stale,
    mark_document_summaries_stale,
)
from app.modules.projects.service import ProjectService
from app.modules.system.service import record_audit
from app.modules.test_management.service import TestManagementService

_AssetCollector = Callable[[Session, AuthContext, int, int], list[dict[str, Any]]]


def _collect_api_definitions(db: Session, auth: AuthContext, project_id: int, limit: int) -> list[dict[str, Any]]:
    page = ApiTestingService.list_definitions(db, auth, project_id, page=1, page_size=limit)
    return [
        {
            "title": f"[接口文档] {api.method} {api.path} - {api.name}",
            "category": "api_doc",
            "source_ref": f"api_definition:{api.id}",
            "content": (
                f"# 接口：{api.name}\n\n"
                f"- 方法与路径：`{api.method} {api.path}`\n"
                f"- 请求体类型：{api.body_type}\n"
                f"- 描述：{api.description or '无'}\n"
            ),
            "metadata": {"asset_type": "api_definition", "asset_id": api.id, "method": api.method, "path": api.path},
        }
        for api in page.items
    ]


def _collect_test_cases(db: Session, auth: AuthContext, project_id: int, limit: int) -> list[dict[str, Any]]:
    page = TestManagementService.list_cases(db, auth, project_id, page=1, page_size=limit)
    return [
        {
            "title": f"[测试用例] {tc.title}",
            "category": "test_case",
            "source_ref": f"test_case:{tc.id}",
            "content": (
                f"# 测试用例：{tc.title}\n\n"
                f"- 类型：{tc.case_type} | 优先级：{tc.priority} | 评审状态：{tc.review_status}\n"
                f"- 前置条件：{tc.preconditions or '无'}\n"
                f"- 预期结果：{tc.expected_result or '无'}\n"
            ),
            "metadata": {"asset_type": "test_case", "asset_id": tc.id, "case_type": tc.case_type, "priority": tc.priority},
        }
        for tc in page.items
    ]


def _collect_test_suites(db: Session, auth: AuthContext, project_id: int, limit: int) -> list[dict[str, Any]]:
    suites = TestManagementService.list_suites(db, auth, project_id)[:limit]
    return [
        {
            "title": f"[测试套件] {s.name}",
            "category": "test_case",
            "source_ref": f"test_suite:{s.id}",
            "content": f"# 测试套件：{s.name}\n\n说明：{s.description or '无'}",
            "metadata": {"asset_type": "test_suite", "asset_id": s.id},
        }
        for s in suites
    ]


def _collect_business_scenarios(db: Session, auth: AuthContext, project_id: int, limit: int) -> list[dict[str, Any]]:
    scenarios = TestManagementService.list_scenarios(db, auth, project_id)[:limit]
    items: list[dict[str, Any]] = []
    for sc in scenarios:
        steps_desc = "\n".join(f"- 步骤 {idx + 1}: {st}" for idx, st in enumerate(sc.steps or []))
        items.append(
            {
                "title": f"[业务流程] {sc.name}",
                "category": "business_flow",
                "source_ref": f"business_scenario:{sc.id}",
                "content": f"# 业务流程：{sc.name}\n\n说明：{sc.description or '无'}\n\n## 流程步骤\n{steps_desc}",
                "metadata": {"asset_type": "business_scenario", "asset_id": sc.id},
            }
        )
    return items


def _collect_defects(db: Session, auth: AuthContext, project_id: int, limit: int) -> list[dict[str, Any]]:
    page = DefectService.list_defects(db, auth, project_id, page=1, page_size=limit)
    return [
        {
            "title": f"[历史缺陷] {bug.defect_key} {bug.title}",
            "category": "defect",
            "source_ref": f"defect:{bug.id}",
            "content": (
                f"# 历史缺陷：{bug.defect_key} {bug.title}\n\n"
                f"- 严重程度：{bug.severity} | 优先级：{bug.priority} | 状态：{bug.status}\n"
                f"- 复现步骤：{bug.reproduction_steps or '无'}\n"
            ),
            "metadata": {"asset_type": "defect", "asset_id": bug.id, "defect_key": bug.defect_key, "severity": bug.severity},
        }
        for bug in page.items
    ]


def _collect_project_overview(db: Session, auth: AuthContext, project_id: int, _limit: int) -> list[dict[str, Any]]:
    proj = ProjectService.get_project(db, auth, project_id)
    return [
        {
            "title": f"[项目业务说明] {proj.name} ({proj.key})",
            "category": "business_doc",
            "source_ref": f"project_overview:{proj.id}",
            "content": f"# 项目概述：{proj.name}\n\n标识：{proj.key}\n\n描述：{proj.description or '无'}",
            "metadata": {"asset_type": "project_overview", "asset_id": proj.id},
        }
    ]


_ASSET_COLLECTORS: dict[str, _AssetCollector] = {
    "api_definition": _collect_api_definitions,
    "test_case": _collect_test_cases,
    "test_suite": _collect_test_suites,
    "business_scenario": _collect_business_scenarios,
    "defect": _collect_defects,
    "project_overview": _collect_project_overview,
}


def collect_authorized_business_items(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    asset_type: str,
    limit: int,
) -> list[dict[str, Any]]:
    """通过各业务模块公开服务接口拉取可索引文本，禁止跨模块直接查表。"""
    collector = _ASSET_COLLECTORS.get(asset_type)
    if collector is None:
        return []
    return collector(db, auth, project_id, limit)


def _validate_sync_authorization(
    db: Session, auth: AuthContext, project_id: int, body: BusinessAssetSyncRequest
) -> KnowledgeBase:
    if not body.authorized:
        raise AppError(403, "BUSINESS_ASSET_NOT_AUTHORIZED", "必须显式确认 authorized=true 才允许同步项目业务资产")

    invalid = [a for a in body.asset_types if a not in BUSINESS_ASSET_TYPES]
    if invalid:
        raise AppError(400, "INVALID_ASSET_TYPE", f"不支持的业务资产类型：{', '.join(invalid)}")

    kb = resolve_kb(db, project_id=project_id, kb_id=body.knowledge_base_id, user_id=auth.user_id)
    allowed_set = set(kb.authorized_asset_types or [])
    unauthorized = [a for a in body.asset_types if a not in allowed_set]
    if unauthorized:
        raise AppError(
            403,
            "ASSET_TYPE_NOT_WHITELISTED",
            f"知识库 [{kb.name}] 未授权同步以下业务资产类型：{', '.join(unauthorized)}，请先在知识库配置中授权",
        )
    return kb


def _index_and_record_synced_doc(
    db: Session, *, doc: KnowledgeDocument, org_id: int, user_id: int | None, job_id: int, change_note: str
) -> str:
    """写入文档版本快照、执行索引流水线并同事务记录自动摘要意图。"""
    db.add(
        KnowledgeDocumentVersion(
            document_id=doc.id, project_id=doc.project_id, version_number=doc.current_version,
            content_hash=doc.content_hash, content_snapshot=doc.content,
            change_note=change_note, index_status="pending", created_by=user_id,
        )
    )
    res = index_document_pipeline(db, doc=doc, org_id=org_id, user_id=user_id, job_id=job_id)
    proj_rev = str(res.get("projection_revision") or "")
    record_auto_summary_intent(
        db, doc=doc, projection_revision=proj_rev, trigger_event="business_sync", source_or_scope_changed=True
    )
    return proj_rev


def _upsert_synced_item(
    db: Session, *, project_id: int, org_id: int, kb_id: int, user_id: int | None, job_id: int, item: dict[str, Any],
) -> tuple[int | None, bool, str]:
    """写入或增量更新单条同步资产，返回 (document_id_if_synced, skipped_unchanged, projection_revision)。"""
    chash = compute_content_hash(item["content"])
    existing = db.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.project_id == project_id, KnowledgeDocument.knowledge_base_id == kb_id,
            KnowledgeDocument.source_ref == item["source_ref"], KnowledgeDocument.deleted_at.is_(None),
        )
    )
    if existing is not None:
        if existing.content_hash == chash and existing.index_status == "indexed":
            return None, True, ""
        existing.title, existing.content, existing.content_hash = item["title"][:200], item["content"], chash
        existing.current_version += 1
        existing.metadata_json = item["metadata"]
        mark_document_summaries_stale(
            db, project_id=project_id, document_id=existing.id,
            reason=f"业务资产增量同步更新至 v{existing.current_version}",
        )
        mark_aggregate_summaries_stale(
            db, project_id=project_id, knowledge_base_id=kb_id,
            reason=f"业务资产文档「{existing.title}」内容已同步更新",
        )
        proj_rev = _index_and_record_synced_doc(
            db, doc=existing, org_id=org_id, user_id=user_id, job_id=job_id, change_note="业务资产增量同步"
        )
        return existing.id, False, proj_rev

    doc = KnowledgeDocument(
        project_id=project_id, knowledge_base_id=kb_id, title=item["title"][:200], category=item["category"],
        source_type="business_asset", source_origin="business_sync", source_ref=item["source_ref"],
        content=item["content"], content_hash=chash, current_version=1, index_status="pending",
        metadata_json=item["metadata"], created_by=user_id,
    )
    db.add(doc)
    db.flush()
    proj_rev = _index_and_record_synced_doc(
        db, doc=doc, org_id=org_id, user_id=user_id, job_id=job_id, change_note="业务资产首次授权同步"
    )
    return doc.id, False, proj_rev


def _dispatch_synced_auto_summaries(
    db: Session, *, synced_projections: list[tuple[int, str]], org_id: int, auth: AuthContext
) -> None:
    """在同步事务提交后逐篇触发幂等自动摘要调度。"""
    for synced_doc_id, proj_rev in synced_projections:
        synced_doc = db.get(KnowledgeDocument, synced_doc_id)
        if synced_doc is not None:
            schedule_auto_summary_after_commit(
                db, doc=synced_doc, org_id=org_id, user_id=auth.user_id, trigger_event="business_sync",
                source_or_scope_changed=True, projection_revision=proj_rev, auth=auth,
            )


def sync_business_assets(
    db: Session, auth: AuthContext, project_id: int, body: BusinessAssetSyncRequest
) -> BusinessAssetSyncOut:
    """将经明确授权的项目业务资产通过模块公开接口同步并增量索引到知识库。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    kb = _validate_sync_authorization(db, auth, project_id, body)
    job = ExecutionService.create_job(
        db, org_id=org_id, project_id=project_id, job_type="knowledge_business_sync", user_id=auth.user_id,
        payload={"knowledge_base_id": kb.id, "asset_types": body.asset_types}, is_idempotent=True, max_retries=1,
    )
    synced_ids: list[int] = []
    synced_projections: list[tuple[int, str]] = []
    skipped_unchanged = 0
    try:
        for asset_type in body.asset_types:
            raw_items = collect_authorized_business_items(
                db, auth, project_id, asset_type=asset_type, limit=body.limit_per_type
            )
            for item in raw_items:
                doc_id, skipped, proj_rev = _upsert_synced_item(
                    db, project_id=project_id, org_id=org_id, kb_id=kb.id,
                    user_id=auth.user_id, job_id=job.id, item=item,
                )
                if skipped:
                    skipped_unchanged += 1
                elif doc_id is not None:
                    synced_ids.append(doc_id)
                    synced_projections.append((doc_id, proj_rev))
        ExecutionService.finish_job(db, job, status="succeeded")
        record_audit(
            db, action="knowledge.business_sync", resource_type="knowledge_base", resource_id=kb.id,
            summary=f"授权同步业务资产（{','.join(body.asset_types)}）：新增/更新 {len(synced_ids)} 篇，跳过未变 {skipped_unchanged} 篇",
            actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
        )
        db.commit()
    except Exception as exc:  # noqa: BLE001
        ExecutionService.finish_job(db, job, status="failed", error_message=str(exc)[:1000])
        db.commit()
        raise

    _dispatch_synced_auto_summaries(db, synced_projections=synced_projections, org_id=org_id, auth=auth)
    return BusinessAssetSyncOut(
        knowledge_base_id=kb.id, synced_count=len(synced_ids), skipped_unchanged=skipped_unchanged,
        asset_types=list(body.asset_types), document_ids=synced_ids, job_id=job.id,
    )
