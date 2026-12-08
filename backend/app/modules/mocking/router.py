"""Mock 管理 REST API 路由与受控项目隔离 Mock 运行期入口。"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context, require_project_role
from app.core.pagination import PaginatedResponse
from app.modules.mocking.models import MockRequestLog, MockRule
from app.modules.mocking.rule_matcher import match_path_pattern
from app.modules.mocking.schemas import (
    MockLogOut,
    MockRuleCreate,
    MockRuleOut,
    MockRuleOverlapCheckRequest,
    MockRuleTestOut,
    MockRuleTestRequest,
    MockRuleUpdate,
    MockScenarioStateOut,
)
from app.modules.mocking.service import MockingService, _unpack_match_meta

router = APIRouter(tags=["mocking"])


def _patterns_overlap(pat_a: str, pat_b: str) -> tuple[bool, bool, bool]:
    sample_a = "/" + re.sub(r"\{[^}]+\}", "sample_param", pat_a).replace("*", "sample/wild").lstrip("/")
    sample_b = "/" + re.sub(r"\{[^}]+\}", "sample_param", pat_b).replace("*", "sample/wild").lstrip("/")
    b_matches_a = match_path_pattern(pat_b, sample_a)[0]
    a_matches_b = match_path_pattern(pat_a, sample_b)[0]
    return b_matches_a or a_matches_b, b_matches_a, a_matches_b


@router.get("/projects/{project_id}/mock-rules", response_model=list[MockRuleOut])
def list_mock_rules(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[MockRuleOut]:
    return MockingService.list_rules(db, auth, project_id)


@router.get("/projects/{project_id}/mock-rules/precedence")
def list_mock_rule_precedence(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    require_project_role(db, auth, project_id, min_role="viewer")
    rules = list(db.scalars(select(MockRule).where(MockRule.project_id == project_id, MockRule.enabled.is_(True)).order_by(MockRule.id.asc())).all())
    out: list[dict[str, Any]] = []
    for idx, r in enumerate(rules, start=1):
        overlaps, shadowed = [], []
        for jdx, o in enumerate(rules, start=1):
            if o.id == r.id or o.method != r.method:
                continue
            if r.scenario_name and o.scenario_name == r.scenario_name and r.required_state != o.required_state:
                continue
            ov, o_cov_r, _ = _patterns_overlap(r.path_pattern, o.path_pattern)
            if ov:
                overlaps.append({"rule_id": o.id, "name": o.name, "path_pattern": o.path_pattern, "priority_rank": jdx})
                if jdx < idx and o_cov_r:
                    shadowed.append(o.id)
        out.append({"rule_id": r.id, "name": r.name, "method": r.method, "path_pattern": r.path_pattern, "priority_rank": idx, "overlaps_with": overlaps, "shadowed_by_rule_ids": shadowed})
    return out


@router.post("/projects/{project_id}/mock-rules/check-overlap")
def check_mock_rule_overlap(
    project_id: int,
    body: MockRuleOverlapCheckRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_project_role(db, auth, project_id, min_role="viewer")
    method = body.method.upper()
    rules = db.scalars(select(MockRule).where(MockRule.project_id == project_id, MockRule.enabled.is_(True), MockRule.method == method).order_by(MockRule.id.asc())).all()
    conflicts, shadowed_by = [], []
    for idx, r in enumerate(rules, start=1):
        if body.rule_id is not None and r.id == body.rule_id:
            continue
        if body.scenario_name and r.scenario_name == body.scenario_name and body.required_state != r.required_state:
            continue
        overlaps, r_cov_cand, cand_cov_r = _patterns_overlap(body.path_pattern, r.path_pattern)
        if not overlaps:
            continue
        ch, _, _ = _unpack_match_meta(r.match_headers)
        is_higher = body.rule_id is None or r.id < body.rule_id
        shadows = bool(is_higher and r_cov_cand and not ch and not (r.match_query or {}))
        item = {"rule_id": r.id, "name": r.name, "path_pattern": r.path_pattern, "priority_rank": idx, "covers_candidate": r_cov_cand, "candidate_covers_rule": cand_cov_r, "shadows_candidate": shadows}
        conflicts.append(item)
        if shadows:
            shadowed_by.append(item)
    return {"has_overlap": bool(conflicts), "is_shadowed": bool(shadowed_by), "conflicts": conflicts, "shadowed_by": shadowed_by}


@router.post("/projects/{project_id}/mock-rules", response_model=MockRuleOut, status_code=status.HTTP_201_CREATED)
def create_mock_rule(
    project_id: int,
    body: MockRuleCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> MockRuleOut:
    return MockingService.create_rule(db, auth, project_id, body.model_dump())


@router.patch("/projects/{project_id}/mock-rules/{rule_id}", response_model=MockRuleOut)
def update_mock_rule(
    project_id: int,
    rule_id: int,
    body: MockRuleUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> MockRuleOut:
    return MockingService.update_rule(db, auth, project_id, rule_id, body.model_dump(exclude_unset=True))


@router.delete("/projects/{project_id}/mock-rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_mock_rule(
    project_id: int,
    rule_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> None:
    MockingService.delete_rule(db, auth, project_id, rule_id)


@router.patch("/projects/{project_id}/mock-rules/{rule_id}/toggle", response_model=MockRuleOut)
def toggle_mock_rule(
    project_id: int,
    rule_id: int,
    enabled: bool,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> MockRuleOut:
    return MockingService.toggle_rule(db, auth, project_id, rule_id, enabled)


@router.post("/projects/{project_id}/mock-rules/{rule_id}/test", response_model=MockRuleTestOut)
def test_mock_rule(
    project_id: int,
    rule_id: int,
    body: MockRuleTestRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> MockRuleTestOut:
    return MockingService.test_rule(db, auth, project_id, rule_id, body)


@router.get("/projects/{project_id}/mock-scenarios", response_model=list[MockScenarioStateOut])
def list_mock_scenarios(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[MockScenarioStateOut]:
    return MockingService.list_scenarios(db, auth, project_id)


@router.post("/projects/{project_id}/mock-scenarios/reset")
def reset_mock_scenarios(
    project_id: int,
    scenario_name: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    reset_count = MockingService.reset_scenarios(db, auth, project_id, scenario_name=scenario_name)
    return {"reset_count": reset_count}


@router.get("/projects/{project_id}/mock-logs", response_model=list[MockLogOut])
def list_mock_logs(
    project_id: int,
    rule_id: int | None = Query(default=None),
    method: str | None = Query(default=None),
    response_status: int | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[MockLogOut]:
    rows = MockingService.list_logs(
        db, auth, project_id, rule_id=rule_id, method=method, response_status=response_status
    )
    return [MockLogOut.model_validate(item) for item in rows]


@router.get("/projects/{project_id}/mock-logs/paged", response_model=PaginatedResponse[MockLogOut])
def list_mock_logs_paged(
    project_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    rule_id: int | None = Query(default=None),
    method: str | None = Query(default=None),
    response_status: int | None = Query(default=None),
    path: str | None = Query(default=None),
    start_at: datetime | None = Query(default=None),
    end_at: datetime | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[MockLogOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    stmt = select(MockRequestLog).where(MockRequestLog.project_id == project_id)
    if rule_id is not None:
        stmt = stmt.where(MockRequestLog.rule_id == rule_id)
    if method:
        stmt = stmt.where(MockRequestLog.method == method.upper())
    if response_status is not None:
        stmt = stmt.where(MockRequestLog.response_status == response_status)
    if path:
        stmt = stmt.where(MockRequestLog.path.ilike(f"%{path.strip()}%"))
    if start_at is not None:
        stmt = stmt.where(MockRequestLog.created_at >= start_at)
    if end_at is not None:
        stmt = stmt.where(MockRequestLog.created_at <= end_at)
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    rows = db.scalars(stmt.order_by(MockRequestLog.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    return PaginatedResponse(items=[MockLogOut.model_validate(i) for i in rows], total=total, page=page, page_size=page_size)


@router.delete("/projects/{project_id}/mock-logs")
def clear_mock_logs(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    deleted = MockingService.clear_logs(db, auth, project_id)
    return {"deleted": deleted}


@router.api_route(
    "/mock/{project_id}/{subpath:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    include_in_schema=False,
)
async def serve_mock_endpoint(project_id: int, subpath: str, request: Request, db: Session = Depends(get_db)) -> Response:
    raw_body = (await request.body()).decode("utf-8", errors="ignore")
    status_code, resp_headers, body = await MockingService.dispatch_mock_request(
        db,
        project_id=project_id,
        method=request.method,
        path=subpath,
        headers=dict(request.headers),
        query=dict(request.query_params),
        raw_body=raw_body,
    )
    if isinstance(body, (dict, list)):
        return JSONResponse(status_code=status_code, content=body, headers=resp_headers)
    return Response(status_code=status_code, content=str(body or ""), headers=resp_headers)
