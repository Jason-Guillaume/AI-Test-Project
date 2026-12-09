"""Web UI 步骤资产引用影响分析、运行历史快照与业务用例执行绑定服务。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.execution.models import Artifact, TestRun
from app.modules.test_management.asset_models import TestCaseExecutionLink
from app.modules.test_management.models import TestCase
from app.modules.test_management.schemas.execution import ExecutionLinkOut
from app.modules.test_management.services.execution_link_service import resolve_assets, to_link_out
from app.modules.web_testing.schemas import (
    WebUiAssetBindCaseRequest,
    WebUiAssetBoundCaseRef,
    WebUiAssetRecentRunRef,
    WebUiAssetReferencesOut,
    WebUiAssetRunOut,
)
from app.modules.web_testing.step_asset_service import load_web_asset


def _load_asset_run_rows(db: Session, project_id: int, asset_id: int, *, limit: int = 20) -> list[TestRun]:
    return list(
        db.scalars(
            select(TestRun)
            .where(
                TestRun.project_id == project_id,
                TestRun.run_type == "web",
                TestRun.summary_json["asset_id"].astext == str(asset_id),
            )
            .order_by(TestRun.created_at.desc(), TestRun.id.desc())
            .limit(limit)
        ).all()
    )


def _artifact_ids_by_kind(db: Session, run_ids: list[int]) -> dict[int, dict[str, list[int]]]:
    if not run_ids:
        return {}
    rows = db.execute(
        select(Artifact.run_id, Artifact.id, Artifact.kind)
        .where(Artifact.run_id.in_(run_ids))
        .order_by(Artifact.id.asc())
    ).all()
    out: dict[int, dict[str, list[int]]] = {}
    for run_id, art_id, kind in rows:
        bucket = out.setdefault(int(run_id), {"all": [], "screenshot": [], "trace": []})
        bucket["all"].append(int(art_id))
        if kind == "screenshot":
            bucket["screenshot"].append(int(art_id))
        elif kind == "trace":
            bucket["trace"].append(int(art_id))
    return out


def get_web_asset_references(
    db: Session, auth: AuthContext, project_id: int, asset_id: int
) -> WebUiAssetReferencesOut:
    require_project_role(db, auth, project_id, min_role="viewer")
    load_web_asset(db, project_id, asset_id)
    link_rows = db.execute(
        select(TestCaseExecutionLink, TestCase.title, TestCase.version)
        .join(TestCase, TestCase.id == TestCaseExecutionLink.case_id)
        .where(
            TestCaseExecutionLink.project_id == project_id,
            TestCaseExecutionLink.asset_type == "web_ui_asset",
            TestCaseExecutionLink.asset_id == asset_id,
            TestCase.deleted_at.is_(None),
        )
        .order_by(TestCaseExecutionLink.id.desc())
    ).all()
    bound_cases = [
        WebUiAssetBoundCaseRef(
            link_id=lk.id,
            case_id=lk.case_id,
            case_title=title,
            case_version=version,
            coverage_role=lk.coverage_role,
            is_required=lk.is_required,
            status=lk.status,
        )
        for lk, title, version in link_rows
    ]
    runs = _load_asset_run_rows(db, project_id, asset_id, limit=20)
    art_map = _artifact_ids_by_kind(db, [r.id for r in runs])
    recent_runs = [
        WebUiAssetRecentRunRef(
            run_id=r.id,
            name=r.name,
            status=r.status,
            environment_id=r.environment_id,
            is_draft_debug=bool((r.summary_json or {}).get("is_draft_debug", False)),
            asset_version=(r.summary_json or {}).get("asset_version"),
            screenshot_artifact_ids=art_map.get(r.id, {}).get("screenshot", []),
            trace_artifact_ids=art_map.get(r.id, {}).get("trace", []),
            artifact_ids=art_map.get(r.id, {}).get("all", []),
            created_at=r.created_at,
        )
        for r in runs
    ]
    active_count = sum(1 for item in bound_cases if item.status == "active")
    return WebUiAssetReferencesOut(
        asset_id=asset_id,
        bound_case_count=len(bound_cases),
        active_link_count=active_count,
        recent_run_count=len(recent_runs),
        can_delete=len(bound_cases) == 0,
        bound_cases=bound_cases,
        recent_runs=recent_runs,
    )


def list_web_asset_runs(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    asset_id: int | None = None,
    page: int = 1,
    page_size: int = 20,
) -> PaginatedResponse[WebUiAssetRunOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    stmt = select(TestRun).where(TestRun.project_id == project_id, TestRun.run_type == "web")
    if asset_id is not None:
        load_web_asset(db, project_id, asset_id)
        stmt = stmt.where(TestRun.summary_json["asset_id"].astext == str(asset_id))
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    runs = db.scalars(
        stmt.order_by(TestRun.created_at.desc(), TestRun.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    art_map = _artifact_ids_by_kind(db, [r.id for r in runs])
    items = []
    for r in runs:
        sj = r.summary_json or {}
        arts = art_map.get(r.id, {})
        items.append(
            WebUiAssetRunOut(
                run_id=r.id,
                name=r.name,
                status=r.status,
                browser=str(sj.get("browser") or "chromium"),
                environment_id=r.environment_id,
                asset_id=sj.get("asset_id"),
                asset_version=sj.get("asset_version"),
                is_draft_debug=bool(sj.get("is_draft_debug", False)),
                steps_snapshot=list(sj.get("steps_snapshot") or []),
                screenshot_artifact_ids=arts.get("screenshot", []),
                trace_artifact_ids=arts.get("trace", []),
                artifact_ids=arts.get("all", []),
                duration_ms=r.duration_ms,
                created_at=r.created_at,
            )
        )
    return PaginatedResponse(items=items, total=total, page=page, page_size=page_size)


def list_web_asset_links(
    db: Session, auth: AuthContext, project_id: int, asset_id: int
) -> list[ExecutionLinkOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    load_web_asset(db, project_id, asset_id)
    links = list(
        db.scalars(
            select(TestCaseExecutionLink)
            .where(
                TestCaseExecutionLink.project_id == project_id,
                TestCaseExecutionLink.asset_type == "web_ui_asset",
                TestCaseExecutionLink.asset_id == asset_id,
            )
            .order_by(TestCaseExecutionLink.id.desc())
        ).all()
    )
    summaries = resolve_assets(db, project_id, [("web_ui_asset", asset_id)])
    return [to_link_out(lk, summaries.get(("web_ui_asset", asset_id))) for lk in links]


def bind_web_asset_to_case(
    db: Session,
    auth: AuthContext,
    project_id: int,
    asset_id: int,
    body: WebUiAssetBindCaseRequest,
) -> ExecutionLinkOut:
    require_project_role(db, auth, project_id, min_role="tester")
    asset = load_web_asset(db, project_id, asset_id)
    if asset.is_archived:
        raise AppError(409, "WEB_ASSET_ARCHIVED", "已归档 Web UI 资产不可绑定到用例")
    case = db.scalar(
        select(TestCase).where(
            TestCase.id == body.case_id, TestCase.project_id == project_id, TestCase.deleted_at.is_(None)
        )
    )
    if case is None:
        raise AppError(404, "TEST_CASE_NOT_FOUND", "测试用例不存在或不属于当前项目")
    exists = db.scalar(
        select(TestCaseExecutionLink.id).where(
            TestCaseExecutionLink.case_id == body.case_id,
            TestCaseExecutionLink.asset_type == "web_ui_asset",
            TestCaseExecutionLink.asset_id == asset_id,
        )
    )
    if exists is not None:
        raise AppError(409, "EXECUTION_LINK_EXISTS", "该 Web UI 资产已绑定到当前用例")
    link = TestCaseExecutionLink(
        project_id=project_id,
        case_id=body.case_id,
        asset_type="web_ui_asset",
        asset_id=asset_id,
        asset_revision=str(asset.version),
        coverage_role=body.coverage_role,
        is_required=body.is_required,
        version=1,
        provenance="manual",
        note=body.note,
        created_by=auth.user_id,
    )
    db.add(link)
    db.commit()
    db.refresh(link)
    summary = resolve_assets(db, project_id, [("web_ui_asset", asset_id)]).get(("web_ui_asset", asset_id))
    return to_link_out(link, summary)


def unbind_web_asset_from_case(
    db: Session, auth: AuthContext, project_id: int, asset_id: int, link_id: int
) -> dict[str, Any]:
    require_project_role(db, auth, project_id, min_role="tester")
    load_web_asset(db, project_id, asset_id)
    link = db.scalar(
        select(TestCaseExecutionLink).where(
            TestCaseExecutionLink.id == link_id,
            TestCaseExecutionLink.project_id == project_id,
            TestCaseExecutionLink.asset_type == "web_ui_asset",
            TestCaseExecutionLink.asset_id == asset_id,
        )
    )
    if link is None:
        raise AppError(404, "EXECUTION_LINK_NOT_FOUND", "执行绑定不存在")
    db.delete(link)
    db.commit()
    return {"deleted": link_id}
