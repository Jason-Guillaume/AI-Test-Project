"""需求覆盖率统计与追踪矩阵服务。"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.modules.execution.models import TestResult
from app.modules.test_management.models import (
    TestCase,
    TestPoint,
    TestRequirement,
    TestScope,
    TestStrategy,
)
from app.modules.test_management.schemas.requirements import (
    RequirementCoverageRow,
    TestCoverageSummary,
)


def _index_case_statuses(db: Session, project_id: int) -> dict[int, str]:
    results = db.scalars(
        select(TestResult)
        .where(TestResult.project_id == project_id, TestResult.case_id.is_not(None))
        .order_by(TestResult.id.desc())
    ).all()
    latest: dict[int, str] = {}
    for r in results:
        if r.case_id is not None and r.case_id not in latest:
            latest[r.case_id] = r.status
    return latest


def _index_cases(cases: list[TestCase]) -> tuple[dict[int, list[TestCase]], dict[int, list[TestCase]]]:
    cases_by_point: dict[int, list[TestCase]] = {}
    cases_by_req: dict[int, list[TestCase]] = {}
    for c in cases:
        if c.test_point_id is not None:
            cases_by_point.setdefault(c.test_point_id, []).append(c)
        if c.requirement_id is not None:
            cases_by_req.setdefault(c.requirement_id, []).append(c)
    return cases_by_point, cases_by_req


def _build_requirement_row(
    req: TestRequirement,
    *,
    scopes: list[TestScope],
    strategies: list[TestStrategy],
    points: list[TestPoint],
    cases_by_point: dict[int, list[TestCase]],
    cases_by_req: dict[int, list[TestCase]],
    latest_status_by_case: dict[int, str],
) -> tuple[RequirementCoverageRow, bool]:
    req_scopes = [s for s in scopes if s.requirement_id == req.id]
    req_strategies = [s for s in strategies if s.requirement_id == req.id]
    req_points = [p for p in points if p.requirement_id == req.id]
    req_case_map: dict[int, TestCase] = {c.id: c for c in cases_by_req.get(req.id, [])}
    for point in req_points:
        for c in cases_by_point.get(point.id, []):
            req_case_map[c.id] = c
    req_cases = list(req_case_map.values())
    covered_pts = sum(1 for p in req_points if cases_by_point.get(p.id))
    passed = sum(1 for c in req_cases if latest_status_by_case.get(c.id) == "passed")
    failed = sum(1 for c in req_cases if latest_status_by_case.get(c.id) in {"failed", "error"})
    rate = round((covered_pts / len(req_points)) * 100, 2) if req_points else (100.0 if req_cases else 0.0)
    row = RequirementCoverageRow(
        requirement_id=req.id,
        code=req.code,
        title=req.title,
        scope_count=len(req_scopes),
        strategy_count=len(req_strategies),
        point_count=len(req_points),
        case_count=len(req_cases),
        covered_point_count=covered_pts,
        latest_passed_cases=passed,
        latest_failed_cases=failed,
        point_coverage_rate=rate,
    )
    return row, bool(req_cases)


class RequirementCoverageService:
    """需求→范围→策略→测试点→测试用例→最近执行结果覆盖率汇总服务。"""

    @staticmethod
    def get_coverage(db: Session, auth: AuthContext, project_id: int) -> TestCoverageSummary:
        """汇总 需求→范围→策略→测试点→测试用例→最近执行结果 的覆盖率矩阵。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        reqs = list(
            db.scalars(
                select(TestRequirement)
                .where(TestRequirement.project_id == project_id, TestRequirement.deleted_at.is_(None))
                .order_by(TestRequirement.id.asc())
            ).all()
        )
        scopes = list(
            db.scalars(
                select(TestScope).where(TestScope.project_id == project_id, TestScope.deleted_at.is_(None))
            ).all()
        )
        strategies = list(
            db.scalars(
                select(TestStrategy).where(TestStrategy.project_id == project_id, TestStrategy.deleted_at.is_(None))
            ).all()
        )
        points = list(
            db.scalars(
                select(TestPoint).where(TestPoint.project_id == project_id, TestPoint.deleted_at.is_(None))
            ).all()
        )
        cases = list(
            db.scalars(
                select(TestCase).where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None))
            ).all()
        )
        latest_status_by_case = _index_case_statuses(db, project_id)
        cases_by_point, cases_by_req = _index_cases(cases)

        rows: list[RequirementCoverageRow] = []
        covered_reqs = 0
        for req in reqs:
            row, has_cases = _build_requirement_row(
                req,
                scopes=scopes,
                strategies=strategies,
                points=points,
                cases_by_point=cases_by_point,
                cases_by_req=cases_by_req,
                latest_status_by_case=latest_status_by_case,
            )
            if has_cases:
                covered_reqs += 1
            rows.append(row)

        total_points = len(points)
        covered_points = sum(1 for p in points if cases_by_point.get(p.id))
        return TestCoverageSummary(
            total_requirements=len(reqs),
            covered_requirements=covered_reqs,
            requirement_coverage_rate=round((covered_reqs / len(reqs)) * 100, 2) if reqs else 0.0,
            total_points=total_points,
            covered_points=covered_points,
            point_coverage_rate=round((covered_points / total_points) * 100, 2) if total_points else 0.0,
            total_cases=len(cases),
            rows=rows,
        )
