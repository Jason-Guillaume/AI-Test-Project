"""用例执行绑定服务：类型化资产注册表、同项目授权校验、增删改查与资产摘要解析。

注册表声明每类资产如何查找、由哪个执行器运行。专业执行器位于上层模块（Web UI、流水线、安全扫描）时，
此处仅通过表名做只读存在性校验，避免反向依赖；用例直接运行时这些类型如实标记为“需在专业页面执行”。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import column, select, table
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.redaction import redact_url
from app.modules.api_testing.models import ApiDefinition
from app.modules.test_management.asset_models import AutomationTest, TestCaseExecutionLink
from app.modules.test_management.models import BusinessScenario, TestCase
from app.modules.test_management.schemas.execution import ExecutionLinkCreate, ExecutionLinkOut, ExecutionLinkUpdate

_PIPELINES = table("pipelines", column("id"), column("project_id"), column("name"), column("archived_at"), column("published_version"))
_SECURITY = table("security_scan_configs", column("id"), column("project_id"), column("name"))
_WEB_UI_ASSETS = table("web_ui_assets", column("id"), column("project_id"), column("name"), column("version"), column("is_archived"))


@dataclass(frozen=True)
class AssetSummary:
    asset_id: int
    title: str
    revision: str
    available: bool


@dataclass(frozen=True)
class AssetTypeSpec:
    label: str
    executor: str  # api / scenario / dedicated / evidence
    resolve: Callable[[Session, int, list[int]], dict[int, AssetSummary]]


def _api(db: Session, pid: int, ids: list[int]) -> dict[int, AssetSummary]:
    rows = db.execute(select(ApiDefinition.id, ApiDefinition.method, ApiDefinition.path, ApiDefinition.version, ApiDefinition.deleted_at)
                      .where(ApiDefinition.project_id == pid, ApiDefinition.id.in_(ids))).all()
    return {r.id: AssetSummary(r.id, f"{r.method} {redact_url(r.path)}", str(r.version), r.deleted_at is None) for r in rows}


def _scenario(db: Session, pid: int, ids: list[int]) -> dict[int, AssetSummary]:
    rows = db.execute(select(BusinessScenario.id, BusinessScenario.name, BusinessScenario.version, BusinessScenario.deleted_at)
                      .where(BusinessScenario.project_id == pid, BusinessScenario.id.in_(ids))).all()
    return {r.id: AssetSummary(r.id, r.name, str(r.version), r.deleted_at is None) for r in rows}


def _web_case(db: Session, pid: int, ids: list[int]) -> dict[int, AssetSummary]:
    rows = db.execute(select(TestCase.id, TestCase.title, TestCase.version, TestCase.deleted_at, TestCase.archived_at)
                      .where(TestCase.project_id == pid, TestCase.id.in_(ids), TestCase.case_type == "web")).all()
    return {r.id: AssetSummary(r.id, r.title, str(r.version), r.deleted_at is None and r.archived_at is None) for r in rows}


def _pipeline(db: Session, pid: int, ids: list[int]) -> dict[int, AssetSummary]:
    rows = db.execute(select(_PIPELINES).where(_PIPELINES.c.project_id == pid, _PIPELINES.c.id.in_(ids))).all()
    return {r.id: AssetSummary(r.id, r.name, str(r.published_version or ""), r.archived_at is None) for r in rows}


def _security(db: Session, pid: int, ids: list[int]) -> dict[int, AssetSummary]:
    rows = db.execute(select(_SECURITY).where(_SECURITY.c.project_id == pid, _SECURITY.c.id.in_(ids))).all()
    return {r.id: AssetSummary(r.id, r.name, "", True) for r in rows}


def _web_ui_asset(db: Session, pid: int, ids: list[int]) -> dict[int, AssetSummary]:
    rows = db.execute(select(_WEB_UI_ASSETS).where(_WEB_UI_ASSETS.c.project_id == pid, _WEB_UI_ASSETS.c.id.in_(ids))).all()
    return {r.id: AssetSummary(r.id, r.name, str(r.version), not bool(r.is_archived)) for r in rows}


def _automation(db: Session, pid: int, ids: list[int]) -> dict[int, AssetSummary]:
    rows = db.scalars(select(AutomationTest).where(AutomationTest.project_id == pid, AutomationTest.id.in_(ids))).all()
    return {
        r.id: AssetSummary(r.id, r.display_name or r.canonical_key, r.last_git_sha[:12], r.status == "active")
        for r in rows
    }


ASSET_TYPES: dict[str, AssetTypeSpec] = {
    "api_definition": AssetTypeSpec("接口", "api", _api),
    "scenario": AssetTypeSpec("业务场景", "scenario", _scenario),
    "web_case": AssetTypeSpec("Web UI 用例", "dedicated", _web_case),
    "web_ui_asset": AssetTypeSpec("Web UI 步骤资产", "dedicated", _web_ui_asset),
    "pipeline": AssetTypeSpec("脚本流水线", "dedicated", _pipeline),
    "security_scan": AssetTypeSpec("安全扫描配置", "dedicated", _security),
    "automation_test": AssetTypeSpec("代码自动化测试", "evidence", _automation),
}


def _spec(asset_type: str) -> AssetTypeSpec:
    spec = ASSET_TYPES.get(asset_type)
    if spec is None:
        raise AppError(422, "EXECUTION_ASSET_TYPE_INVALID", f"不支持的执行资产类型：{asset_type}")
    return spec


def resolve_assets(db: Session, project_id: int, pairs: list[tuple[str, int]]) -> dict[tuple[str, int], AssetSummary]:
    """批量解析资产摘要（每种类型一次查询），不存在或跨项目的资产不会出现在结果中。"""
    grouped: dict[str, list[int]] = {}
    for asset_type, asset_id in pairs:
        grouped.setdefault(asset_type, []).append(asset_id)
    out: dict[tuple[str, int], AssetSummary] = {}
    for asset_type, ids in grouped.items():
        for aid, summary in _spec(asset_type).resolve(db, project_id, list(set(ids))).items():
            out[(asset_type, aid)] = summary
    return out


def _capability_label(executor: str, available: bool) -> str:
    if not available:
        return "unavailable"
    if executor in {"api", "scenario"}:
        return "direct"
    if executor == "evidence":
        return "evidence_only"
    if executor == "dedicated":
        return "dedicated"
    return "unavailable"


def to_link_out(link: TestCaseExecutionLink, summary: AssetSummary | None) -> ExecutionLinkOut:
    spec = ASSET_TYPES.get(link.asset_type)
    executor = spec.executor if spec else "unsupported"
    available = bool(summary and summary.available)
    return ExecutionLinkOut(
        id=link.id, case_id=link.case_id, asset_type=link.asset_type, asset_type_label=spec.label if spec else link.asset_type,
        asset_id=link.asset_id, asset_title=summary.title if summary else "（资产已不存在）",
        asset_revision=link.asset_revision or (summary.revision if summary else ""),
        asset_available=available, executor=executor, capability=_capability_label(executor, available),
        coverage_role=link.coverage_role, is_required=link.is_required, version=link.version,
        status=link.status, provenance=link.provenance, note=link.note,
        created_at=link.created_at,
    )


def _load_case(db: Session, project_id: int, case_id: int) -> TestCase:
    case = db.scalar(select(TestCase).where(TestCase.id == case_id, TestCase.project_id == project_id, TestCase.deleted_at.is_(None)))
    if case is None:
        raise AppError(404, "TEST_CASE_NOT_FOUND", "测试用例不存在")
    return case


class ExecutionLinkService:
    """用例 ↔ 可执行资产绑定的增删改查。"""

    @staticmethod
    def list_links(db: Session, auth: AuthContext, project_id: int, case_id: int) -> list[ExecutionLinkOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        _load_case(db, project_id, case_id)
        links = list(db.scalars(select(TestCaseExecutionLink).where(TestCaseExecutionLink.case_id == case_id)
                                .order_by(TestCaseExecutionLink.id)).all())
        summaries = resolve_assets(db, project_id, [(lk.asset_type, lk.asset_id) for lk in links])
        return [to_link_out(lk, summaries.get((lk.asset_type, lk.asset_id))) for lk in links]

    @staticmethod
    def create_link(db: Session, auth: AuthContext, project_id: int, case_id: int, body: ExecutionLinkCreate) -> ExecutionLinkOut:
        require_project_role(db, auth, project_id, min_role="tester")
        case = _load_case(db, project_id, case_id)
        if body.asset_type == "web_case" and body.asset_id == case.id:
            raise AppError(422, "EXECUTION_LINK_SELF", "用例不能绑定自身")
        summary = resolve_assets(db, project_id, [(body.asset_type, body.asset_id)]).get((body.asset_type, body.asset_id))
        if summary is None or not summary.available:
            raise AppError(404, "EXECUTION_ASSET_NOT_FOUND", "执行资产不存在、已删除或不属于当前项目")
        exists = db.scalar(select(TestCaseExecutionLink.id).where(
            TestCaseExecutionLink.case_id == case_id, TestCaseExecutionLink.asset_type == body.asset_type,
            TestCaseExecutionLink.asset_id == body.asset_id,
        ))
        if exists is not None:
            raise AppError(409, "EXECUTION_LINK_EXISTS", "该执行资产已绑定到当前用例")
        link = TestCaseExecutionLink(
            project_id=project_id, case_id=case_id, asset_type=body.asset_type, asset_id=body.asset_id,
            asset_revision=summary.revision, coverage_role=body.coverage_role, is_required=body.is_required,
            version=1, provenance="manual", note=body.note, created_by=auth.user_id,
        )
        db.add(link)
        db.commit()
        db.refresh(link)
        return to_link_out(link, summary)

    @staticmethod
    def update_link(
        db: Session, auth: AuthContext, project_id: int, case_id: int, link_id: int, body: ExecutionLinkUpdate
    ) -> ExecutionLinkOut:
        require_project_role(db, auth, project_id, min_role="tester")
        link = ExecutionLinkService._load_link(db, project_id, case_id, link_id)
        for field, value in body.model_dump(exclude_unset=True).items():
            setattr(link, field, value)
        link.version = (link.version or 1) + 1
        db.commit()
        db.refresh(link)
        return to_link_out(link, resolve_assets(db, project_id, [(link.asset_type, link.asset_id)]).get((link.asset_type, link.asset_id)))

    @staticmethod
    def delete_link(db: Session, auth: AuthContext, project_id: int, case_id: int, link_id: int) -> dict[str, Any]:
        require_project_role(db, auth, project_id, min_role="tester")
        link = ExecutionLinkService._load_link(db, project_id, case_id, link_id)
        deleted_type, deleted_asset_id = link.asset_type, link.asset_id
        db.delete(link)
        db.flush()
        if deleted_type == "api_definition":
            case = db.scalar(
                select(TestCase).where(
                    TestCase.id == case_id, TestCase.project_id == project_id, TestCase.deleted_at.is_(None)
                )
            )
            if case is not None and case.api_definition_id == deleted_asset_id:
                fallback_api_id = db.scalar(
                    select(TestCaseExecutionLink.asset_id).where(
                        TestCaseExecutionLink.project_id == project_id,
                        TestCaseExecutionLink.case_id == case_id,
                        TestCaseExecutionLink.asset_type == "api_definition",
                        TestCaseExecutionLink.status == "active",
                    ).order_by(TestCaseExecutionLink.id.asc())
                )
                case.api_definition_id = fallback_api_id
        db.commit()
        return {"deleted": link_id}

    @staticmethod
    def _load_link(db: Session, project_id: int, case_id: int, link_id: int) -> TestCaseExecutionLink:
        link = db.scalar(select(TestCaseExecutionLink).where(
            TestCaseExecutionLink.id == link_id, TestCaseExecutionLink.case_id == case_id,
            TestCaseExecutionLink.project_id == project_id,
        ))
        if link is None:
            raise AppError(404, "EXECUTION_LINK_NOT_FOUND", "执行绑定不存在")
        return link
