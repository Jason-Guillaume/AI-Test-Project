"""用例执行证据与覆盖口径：不可变结果历史、由覆盖策略推导的业务用例状态、分层覆盖率。

推导规则：
- 证据来源 = 该用例自身的直接运行结果 + 已绑定（active）代码自动化测试的最终结果；每个来源只取窗口内最新最终结论；
- 只有 full 覆盖来源可以得出 passed/failed；只有 partial 来源时状态为 partial_evidence，绝不视为通过；
- 未执行、已取消的结果不是证据；没有任何证据为 no_evidence；分母为 0 的覆盖率返回 None（界面显示 N/A）。
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.models import TestResult, TestRun
from app.modules.test_management.asset_models import TestCaseExecutionLink
from app.modules.test_management.models import TestCase

_NON_EVIDENCE = ("unexecuted", "cancelled", "pending", "not_run")


def _latest_direct(db: Session, project_id: int, case_ids: list[int] | None, since: datetime, env_id: int | None) -> dict[int, TestResult]:
    stmt = (select(TestResult).join(TestRun, TestRun.id == TestResult.run_id)
            .where(TestResult.project_id == project_id, TestResult.is_final.is_(True), TestResult.case_id.is_not(None),
                   TestResult.status.not_in(_NON_EVIDENCE), TestResult.created_at >= since)
            .distinct(TestResult.case_id).order_by(TestResult.case_id, TestResult.id.desc()))
    if case_ids is not None:
        stmt = stmt.where(TestResult.case_id.in_(case_ids))
    if env_id is not None:
        stmt = stmt.where(TestRun.environment_id == env_id)
    return {r.case_id: r for r in db.scalars(stmt).all()}


def _latest_automation(db: Session, project_id: int, asset_ids: list[int], since: datetime, env_id: int | None) -> dict[int, TestResult]:
    if not asset_ids:
        return {}
    stmt = (select(TestResult).join(TestRun, TestRun.id == TestResult.run_id)
            .where(TestResult.project_id == project_id, TestResult.is_final.is_(True), TestResult.automation_test_id.in_(asset_ids),
                   TestResult.status.not_in(_NON_EVIDENCE), TestResult.created_at >= since)
            .distinct(TestResult.automation_test_id).order_by(TestResult.automation_test_id, TestResult.id.desc()))
    if env_id is not None:
        stmt = stmt.where(TestRun.environment_id == env_id)
    return {r.automation_test_id: r for r in db.scalars(stmt).all()}


def derive_status(full: list[str], partial: list[str]) -> str:
    if full:
        if any(s in {"failed", "error"} for s in full):
            return "failed"
        if any(s == "blocked" for s in full):
            return "blocked"
        if any(s == "passed" for s in full):
            return "passed"
        return "not_verified"
    return "partial_evidence" if partial else "no_evidence"


def _derive_many(db: Session, project_id: int, case_ids: list[int] | None, since: datetime, env_id: int | None) -> tuple[dict[int, str], set[int]]:
    direct = _latest_direct(db, project_id, case_ids, since, env_id)
    link_stmt = select(TestCaseExecutionLink).where(
        TestCaseExecutionLink.project_id == project_id, TestCaseExecutionLink.asset_type == "automation_test",
        TestCaseExecutionLink.status == "active")
    if case_ids is not None:
        link_stmt = link_stmt.where(TestCaseExecutionLink.case_id.in_(case_ids))
    links = list(db.scalars(link_stmt).all())
    auto = _latest_automation(db, project_id, list({lk.asset_id for lk in links}), since, env_id)
    full: dict[int, list[str]] = {}
    partial: dict[int, list[str]] = {}
    for cid, res in direct.items():
        full.setdefault(cid, []).append(res.status)
    for lk in links:
        res = auto.get(lk.asset_id)
        if res is not None:
            (full if lk.coverage_role == "full" else partial).setdefault(lk.case_id, []).append(res.status)
    executed = set(full) | set(partial)
    return {cid: derive_status(full.get(cid, []), partial.get(cid, [])) for cid in executed}, executed


def _rate(num: int, den: int) -> float | None:
    return round(num * 100 / den, 2) if den else None


class CaseEvidenceService:
    @staticmethod
    def case_history(db: Session, auth: AuthContext, project_id: int, case_id: int, *, limit: int = 50) -> dict[str, Any]:
        require_project_role(db, auth, project_id, min_role="viewer")
        case = db.scalar(select(TestCase).where(TestCase.id == case_id, TestCase.project_id == project_id))
        if case is None:
            raise AppError(404, "TEST_CASE_NOT_FOUND", "测试用例不存在")
        links = list(db.scalars(select(TestCaseExecutionLink).where(
            TestCaseExecutionLink.case_id == case_id, TestCaseExecutionLink.asset_type == "automation_test")).all())
        asset_ids = [lk.asset_id for lk in links]
        cond = TestResult.case_id == case_id
        if asset_ids:
            cond = cond | TestResult.automation_test_id.in_(asset_ids)
        rows = db.execute(select(TestResult, TestRun.name, TestRun.run_type, TestRun.environment_id)
                          .join(TestRun, TestRun.id == TestResult.run_id)
                          .where(TestResult.project_id == project_id, cond)
                          .order_by(TestResult.id.desc()).limit(min(max(limit, 1), 200))).all()
        statuses, _ = _derive_many(db, project_id, [case_id], datetime.min.replace(tzinfo=UTC), None)
        return {
            "case_id": case_id, "case_version": case.version,
            "derived_status": statuses.get(case_id, "no_evidence"),
            "coverage_policy": "仅 full 覆盖来源可判定通过/失败；仅 partial 来源为 partial_evidence；未执行不计为证据",
            "results": [{
                "result_id": r.id, "run_id": r.run_id, "run_name": name, "run_type": run_type, "environment_id": env_id,
                "status": r.status, "is_final": r.is_final, "attempt_no": r.attempt_no, "automation_test_id": r.automation_test_id,
                "case_version": (r.metrics_json or {}).get("case_version"), "executed_by": r.executed_by,
                "duration_ms": r.duration_ms, "error_message": r.error_message[:500], "created_at": r.created_at.isoformat(),
            } for r, name, run_type, env_id in rows],
        }

    @staticmethod
    def execution_coverage(
        db: Session, auth: AuthContext, project_id: int, *, days: int = 30, environment_id: int | None = None
    ) -> dict[str, Any]:
        require_project_role(db, auth, project_id, min_role="viewer")
        since = datetime.now(UTC) - timedelta(days=max(1, min(days, 365)))
        cases = db.execute(select(TestCase.id, TestCase.requirement_id, TestCase.test_point_id, TestCase.review_status).where(
            TestCase.project_id == project_id, TestCase.deleted_at.is_(None), TestCase.archived_at.is_(None))).all()
        total = len(cases)
        statuses, executed = _derive_many(db, project_id, None, since, environment_id)
        active_ids = {c.id for c in cases}
        executed &= active_ids
        passed = sum(1 for cid in executed if statuses.get(cid) == "passed")
        linked = sum(1 for c in cases if c.requirement_id or c.test_point_id)
        approved = sum(1 for c in cases if c.review_status == "approved")
        return {
            "window_days": days, "since": since.isoformat(), "environment_id": environment_id,
            "denominator": "未删除且未归档的用例", "total_cases": total,
            "design_linked_cases": linked, "design_linked_rate": _rate(linked, total),
            "approved_cases": approved, "approved_rate": _rate(approved, total),
            "executed_cases": len(executed), "execution_rate": _rate(len(executed), total),
            "verified_pass_cases": passed, "verified_pass_rate": _rate(passed, total),
            "status_breakdown": {s: sum(1 for cid in executed if statuses[cid] == s) for s in sorted({statuses[c] for c in executed})},
        }

    @staticmethod
    def execution_summary(db: Session, auth: AuthContext, project_id: int, case_ids: list[int]) -> dict[str, Any]:
        """列表页按当前页用例批量返回绑定数与推导状态（两次聚合查询，与页大小无关的固定查询次数）。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        ids = list(dict.fromkeys(case_ids))[:200]
        if not ids:
            return {}
        counts = dict(db.execute(select(TestCaseExecutionLink.case_id, func.count()).where(
            TestCaseExecutionLink.project_id == project_id, TestCaseExecutionLink.case_id.in_(ids),
            TestCaseExecutionLink.status == "active").group_by(TestCaseExecutionLink.case_id)).all())
        statuses, _ = _derive_many(db, project_id, ids, datetime.min.replace(tzinfo=UTC), None)
        return {str(cid): {"link_count": counts.get(cid, 0), "derived_status": statuses.get(cid, "no_evidence")} for cid in ids}
