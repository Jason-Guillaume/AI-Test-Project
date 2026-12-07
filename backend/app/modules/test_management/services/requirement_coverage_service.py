"""需求覆盖率统计与当前版本可信度追踪矩阵服务（C6 统一至 C0 证据裁决引擎）。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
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
from app.modules.test_management.services.evidence_collector import evaluate_cases_verdicts
from app.modules.test_management.services.evidence_policy import CaseVerdict


def _rate(num: int, den: int) -> float | None:
    return round((num / den) * 100, 2) if den > 0 else None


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
    verdicts: dict[int, CaseVerdict],
) -> tuple[RequirementCoverageRow, bool, bool]:
    req_scopes = [s for s in scopes if s.requirement_id == req.id]
    req_strategies = [s for s in strategies if s.requirement_id == req.id]
    req_points = [p for p in points if p.requirement_id == req.id]
    req_case_map: dict[int, TestCase] = {c.id: c for c in cases_by_req.get(req.id, [])}
    for point in req_points:
        for c in cases_by_point.get(point.id, []):
            req_case_map[c.id] = c
    req_cases = list(req_case_map.values())
    covered_pts = sum(1 for p in req_points if cases_by_point.get(p.id))
    approved = sum(1 for c in req_cases if c.review_status == "approved")
    executed = sum(1 for c in req_cases if verdicts.get(c.id) and verdicts[c.id].executed)
    verified_pass = sum(
        1 for c in req_cases
        if verdicts.get(c.id) and verdicts[c.id].current_version_verified and verdicts[c.id].status == "passed"
    )
    failed = sum(
        1 for c in req_cases
        if verdicts.get(c.id) and verdicts[c.id].status in {"failed", "blocked"}
    )
    needs_reverify = sum(
        1 for c in req_cases
        if verdicts.get(c.id) and verdicts[c.id].status in {"needs_reverification", "needs_verification"}
    )
    case_cnt = len(req_cases)
    row = RequirementCoverageRow(
        requirement_id=req.id,
        code=req.code,
        title=req.title,
        scope_count=len(req_scopes),
        strategy_count=len(req_strategies),
        point_count=len(req_points),
        case_count=case_cnt,
        covered_point_count=covered_pts,
        approved_cases=approved,
        executed_cases=executed,
        verified_pass_cases=verified_pass,
        needs_reverification_cases=needs_reverify,
        latest_passed_cases=verified_pass,
        latest_failed_cases=failed,
        point_coverage_rate=_rate(covered_pts, len(req_points)),
        execution_rate=_rate(executed, case_cnt),
        verified_pass_rate=_rate(verified_pass, case_cnt),
    )
    all_verified = case_cnt > 0 and verified_pass == case_cnt
    return row, bool(req_cases), all_verified


class RequirementCoverageService:
    """需求→范围→策略→测试点→活跃用例→当前版本可信裁决覆盖率汇总服务。"""

    @staticmethod
    def get_coverage(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        days: int = 30,
        environment_id: int | None = None,
    ) -> TestCoverageSummary:
        """汇总需求设计关联、已审核、已执行与当前版本验证通过率（排除已删与已归档用例，分母 0 返回 None）。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        window = max(1, min(days, 365))
        since = datetime.now(UTC) - timedelta(days=window)
        reqs = list(db.scalars(
            select(TestRequirement).where(
                TestRequirement.project_id == project_id,
                TestRequirement.deleted_at.is_(None),
                TestRequirement.archived_at.is_(None),
            ).order_by(TestRequirement.id.asc())
        ).all())
        scopes = list(db.scalars(select(TestScope).where(TestScope.project_id == project_id, TestScope.deleted_at.is_(None))).all())
        strategies = list(db.scalars(select(TestStrategy).where(TestStrategy.project_id == project_id, TestStrategy.deleted_at.is_(None))).all())
        points = list(db.scalars(select(TestPoint).where(TestPoint.project_id == project_id, TestPoint.deleted_at.is_(None))).all())
        cases = list(db.scalars(select(TestCase).where(
            TestCase.project_id == project_id, TestCase.deleted_at.is_(None), TestCase.archived_at.is_(None)
        )).all())
        verdicts = evaluate_cases_verdicts(db, project_id, cases, since=since, env_id=environment_id)
        cases_by_point, cases_by_req = _index_cases(cases)

        rows: list[RequirementCoverageRow] = []
        covered_reqs, verified_reqs = 0, 0
        for req in reqs:
            row, has_cases, all_verified = _build_requirement_row(
                req, scopes=scopes, strategies=strategies, points=points,
                cases_by_point=cases_by_point, cases_by_req=cases_by_req, verdicts=verdicts,
            )
            if has_cases:
                covered_reqs += 1
            if all_verified:
                verified_reqs += 1
            rows.append(row)

        total_points = len(points)
        covered_points = sum(1 for p in points if cases_by_point.get(p.id))
        total_cases = len(cases)
        approved_cases = sum(1 for c in cases if c.review_status == "approved")
        executed_cases = sum(1 for c in cases if verdicts.get(c.id) and verdicts[c.id].executed)
        verified_pass_cases = sum(
            1 for c in cases
            if verdicts.get(c.id) and verdicts[c.id].current_version_verified and verdicts[c.id].status == "passed"
        )
        needs_reverify_cases = sum(
            1 for c in cases
            if verdicts.get(c.id) and verdicts[c.id].status in {"needs_reverification", "needs_verification"}
        )
        return TestCoverageSummary(
            window_days=window,
            environment_id=environment_id,
            total_requirements=len(reqs),
            covered_requirements=covered_reqs,
            verified_requirements=verified_reqs,
            requirement_coverage_rate=_rate(covered_reqs, len(reqs)),
            verified_requirement_rate=_rate(verified_reqs, len(reqs)),
            total_points=total_points,
            covered_points=covered_points,
            point_coverage_rate=_rate(covered_points, total_points),
            total_cases=total_cases,
            approved_cases=approved_cases,
            executed_cases=executed_cases,
            verified_pass_cases=verified_pass_cases,
            needs_reverification_cases=needs_reverify_cases,
            execution_rate=_rate(executed_cases, total_cases),
            verified_pass_rate=_rate(verified_pass_cases, total_cases),
            rows=rows,
        )
