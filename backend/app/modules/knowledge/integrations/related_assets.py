"""知识文档真实关联业务资产核验服务。

严格原则：
1. 仅信任 `source_origin == "business_sync"` 且带有合法 `source_ref` / `metadata_json` 的文档；
2. 对解析出的业务资产 ID 执行同项目只读存在性核验，过滤已软删、已归档或跨项目记录；
3. 严禁虚构关联关系，严禁导入 `app.modules.agents`。
"""
from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.api_testing.models import ApiDefinition
from app.modules.defects.models import Defect
from app.modules.knowledge.integrations.schemas import RelatedAssetItem, RelatedAssetsResponse
from app.modules.knowledge.models import KnowledgeDocument
from app.modules.projects.models import Project
from app.modules.test_management.models import BusinessScenario, TestCase, TestSuite

_AssetVerifier = Callable[[Session, int, int, str], RelatedAssetItem | None]

_SUPPORTED_ASSET_TYPES = frozenset(
    {
        "api_definition",
        "test_case",
        "test_suite",
        "business_scenario",
        "defect",
        "project_overview",
    }
)


def _parse_business_sync_ref(doc: KnowledgeDocument) -> tuple[str, int, str] | None:
    """从 business_sync 文档的 source_ref 与 metadata_json 中交叉校验并解析资产类型与 ID。"""
    source_ref = (doc.source_ref or "").strip()
    meta = doc.metadata_json if isinstance(doc.metadata_json, dict) else {}

    ref_type: str | None = None
    ref_id: int | None = None
    if ":" in source_ref:
        raw_type, raw_id = source_ref.split(":", 1)
        raw_type = raw_type.strip()
        raw_id = raw_id.strip()
        if raw_type in _SUPPORTED_ASSET_TYPES and raw_id.isdigit():
            ref_type = raw_type
            ref_id = int(raw_id)

    meta_type_raw = meta.get("asset_type")
    meta_id_raw = meta.get("asset_id")
    meta_type = str(meta_type_raw).strip() if isinstance(meta_type_raw, str) else None
    meta_id: int | None = None
    if isinstance(meta_id_raw, int) and not isinstance(meta_id_raw, bool) and meta_id_raw > 0:
        meta_id = meta_id_raw
    elif isinstance(meta_id_raw, str) and meta_id_raw.strip().isdigit():
        meta_id = int(meta_id_raw.strip())

    # 若 source_ref 与 metadata_json 均存在但不一致，视为不可信来源
    if ref_type and meta_type and ref_type != meta_type:
        return None
    if ref_id is not None and meta_id is not None and ref_id != meta_id:
        return None

    asset_type = ref_type or (meta_type if meta_type in _SUPPORTED_ASSET_TYPES else None)
    asset_id = ref_id if ref_id is not None else meta_id
    if not asset_type or asset_id is None or asset_id <= 0:
        return None
    canonical_ref = source_ref if ref_type and ref_id is not None else f"{asset_type}:{asset_id}"
    return asset_type, asset_id, canonical_ref


def _verify_api_definition(
    db: Session, project_id: int, asset_id: int, source_ref: str
) -> RelatedAssetItem | None:
    row = db.scalar(
        select(ApiDefinition).where(
            ApiDefinition.id == asset_id,
            ApiDefinition.project_id == project_id,
            ApiDefinition.deleted_at.is_(None),
        )
    )
    if row is None:
        return None
    return RelatedAssetItem(
        asset_type="api_definition",
        asset_id=row.id,
        title=row.name,
        subtitle=f"{row.method} {row.path}",
        source_ref=source_ref,
        route_path=f"/projects/{project_id}/api-testing",
        metadata={"method": row.method, "path": row.path},
    )


def _verify_test_case(
    db: Session, project_id: int, asset_id: int, source_ref: str
) -> RelatedAssetItem | None:
    row = db.scalar(
        select(TestCase).where(
            TestCase.id == asset_id,
            TestCase.project_id == project_id,
            TestCase.deleted_at.is_(None),
            TestCase.archived_at.is_(None),
        )
    )
    if row is None:
        return None
    return RelatedAssetItem(
        asset_type="test_case",
        asset_id=row.id,
        title=row.title,
        subtitle=f"{row.case_type} · {row.priority}",
        status=row.review_status,
        source_ref=source_ref,
        route_path=f"/projects/{project_id}/test-cases",
        metadata={"case_type": row.case_type, "priority": row.priority},
    )


def _verify_test_suite(
    db: Session, project_id: int, asset_id: int, source_ref: str
) -> RelatedAssetItem | None:
    row = db.scalar(
        select(TestSuite).where(
            TestSuite.id == asset_id,
            TestSuite.project_id == project_id,
            TestSuite.deleted_at.is_(None),
        )
    )
    if row is None:
        return None
    return RelatedAssetItem(
        asset_type="test_suite",
        asset_id=row.id,
        title=row.name,
        subtitle="测试套件",
        source_ref=source_ref,
        route_path=f"/projects/{project_id}/test-cases",
        metadata={"execution_mode": row.execution_mode},
    )


def _verify_business_scenario(
    db: Session, project_id: int, asset_id: int, source_ref: str
) -> RelatedAssetItem | None:
    row = db.scalar(
        select(BusinessScenario).where(
            BusinessScenario.id == asset_id,
            BusinessScenario.project_id == project_id,
            BusinessScenario.deleted_at.is_(None),
        )
    )
    if row is None:
        return None
    return RelatedAssetItem(
        asset_type="business_scenario",
        asset_id=row.id,
        title=row.name,
        subtitle="业务流程场景",
        source_ref=source_ref,
        route_path=f"/projects/{project_id}/test-cases",
        metadata={"step_count": len(row.steps or [])},
    )


def _verify_defect(
    db: Session, project_id: int, asset_id: int, source_ref: str
) -> RelatedAssetItem | None:
    row = db.scalar(
        select(Defect).where(
            Defect.id == asset_id,
            Defect.project_id == project_id,
            Defect.deleted_at.is_(None),
        )
    )
    if row is None:
        return None
    return RelatedAssetItem(
        asset_type="defect",
        asset_id=row.id,
        title=f"{row.defect_key} {row.title}",
        subtitle=f"严重程度：{row.severity}",
        status=row.status,
        source_ref=source_ref,
        route_path=f"/projects/{project_id}/defects",
        metadata={"defect_key": row.defect_key, "severity": row.severity},
    )


def _verify_project_overview(
    db: Session, project_id: int, asset_id: int, source_ref: str
) -> RelatedAssetItem | None:
    if asset_id != project_id:
        return None
    row = db.scalar(
        select(Project).where(
            Project.id == project_id,
            Project.deleted_at.is_(None),
            Project.archived_at.is_(None),
        )
    )
    if row is None:
        return None
    return RelatedAssetItem(
        asset_type="project_overview",
        asset_id=row.id,
        title=f"{row.name} ({row.key})",
        subtitle="项目业务概述",
        source_ref=source_ref,
        route_path=f"/projects/{project_id}",
        metadata={"project_key": row.key},
    )


_ASSET_VERIFIERS: dict[str, _AssetVerifier] = {
    "api_definition": _verify_api_definition,
    "test_case": _verify_test_case,
    "test_suite": _verify_test_suite,
    "business_scenario": _verify_business_scenario,
    "defect": _verify_defect,
    "project_overview": _verify_project_overview,
}


def list_document_related_assets(
    db: Session, auth: AuthContext, project_id: int, document_id: int
) -> RelatedAssetsResponse:
    """查询知识文档经服务端核验的真实关联业务资产（绝不虚构链接）。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    doc = db.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == document_id,
            KnowledgeDocument.project_id == project_id,
            KnowledgeDocument.deleted_at.is_(None),
        )
    )
    if doc is None:
        raise AppError(404, "KNOWLEDGE_DOCUMENT_NOT_FOUND", "知识文档不存在")

    if doc.source_origin != "business_sync":
        return RelatedAssetsResponse(
            document_id=doc.id,
            total=0,
            items=[],
            notice="该文档并非由项目业务资产同步生成，暂无已核验的关联业务资产。",
        )

    parsed = _parse_business_sync_ref(doc)
    if parsed is None:
        return RelatedAssetsResponse(
            document_id=doc.id,
            total=0,
            items=[],
            notice="同步来源标识不完整或存在冲突，暂无可核验的关联业务资产。",
        )

    asset_type, asset_id, source_ref = parsed
    verifier = _ASSET_VERIFIERS.get(asset_type)
    verified_item = verifier(db, project_id, asset_id, source_ref) if verifier else None
    if verified_item is None:
        return RelatedAssetsResponse(
            document_id=doc.id,
            total=0,
            items=[],
            notice="原始业务资产已删除、已归档或不属于当前项目，暂无可访问的关联资产。",
        )

    return RelatedAssetsResponse(
        document_id=doc.id,
        total=1,
        items=[verified_item],
        notice="",
    )


def summarize_related_asset_count(db: Session, project_id: int, doc: KnowledgeDocument) -> int:
    """轻量核验单篇文档的真实关联资产数量（供文档详情卡片复用）。"""
    if doc.source_origin != "business_sync":
        return 0
    parsed = _parse_business_sync_ref(doc)
    if parsed is None:
        return 0
    asset_type, asset_id, source_ref = parsed
    verifier = _ASSET_VERIFIERS.get(asset_type)
    if verifier is None:
        return 0
    return 1 if verifier(db, project_id, asset_id, source_ref) is not None else 0
