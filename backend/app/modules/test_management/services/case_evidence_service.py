"""用例执行证据与覆盖口径对外门面服务（C0 / C3 / C6 唯一聚合入口）。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.evidence_adapter import extract_evidence_envelope
from app.modules.execution.models import TestResult, TestRun
from app.modules.projects.models import Environment
from app.modules.test_management.asset_models import TestCaseExecutionLink
from app.modules.test_management.models import TestCase
from app.modules.test_management.services.evidence_collector import evaluate_cases_verdicts


def _rate(num: int, den: int) -> float | None:
    return round(num * 100 / den, 2) if den else None


def _env_names(db: Session, project_id: int) -> dict[int, str]:
    rows = db.execute(select(Environment.id, Environment.name).where(Environment.project_id == project_id)).all()
    return {int(eid): str(name) for eid, name in rows}


def _format_history_row(
    r: TestResult,
    name: str,
    run_type: str,
    env_id: int | None,
    *,
    project_id: int,
    case: TestCase,
    links: list[TestCaseExecutionLink],
    link_by_id: dict[int, TestCaseExecutionLink],
    env_names: dict[int, str],
) -> dict[str, Any]:
    env = extract_evidence_envelope(
        r.metrics_json, project_id=project_id, run_id=r.run_id, run_type=run_type,
        environment_id=env_id, attempt_no=r.attempt_no, is_final=r.is_final,
        executed_at=r.created_at.isoformat(), automation_test_id=r.automation_test_id,
    )
    lk = link_by_id.get(env.get("binding_id")) if isinstance(env.get("binding_id"), int) else None
    if lk is None and r.automation_test_id is not None:
        lk = next((item for item in links if item.asset_type == "automation_test" and item.asset_id == r.automation_test_id), None)
    role = env.get("coverage_role")
    if (not role or role == "unknown") and lk is not None and not isinstance((r.metrics_json or {}).get("evidence"), dict):
        role = lk.coverage_role
    case_ver = env.get("case_version")
    return {
        "result_id": r.id, "run_id": r.run_id, "run_name": name, "run_type": run_type,
        "environment_id": env_id, "environment_name": env_names.get(env_id, "") if env_id is not None else "",
        "status": r.status, "is_final": r.is_final, "attempt_no": r.attempt_no,
        "automation_test_id": r.automation_test_id,
        "case_version": case_ver, "binding_id": env.get("binding_id") or (lk.id if lk else None),
        "binding_version": env.get("binding_version") or (lk.version if lk else None),
        "asset_type": env.get("asset_type") or (lk.asset_type if lk else None),
        "asset_id": env.get("asset_id") or (lk.asset_id if lk else None),
        "asset_revision": env.get("asset_revision") or (lk.asset_revision if lk else ""),
        "coverage_role": role or "unknown",
        "is_required": bool(env.get("is_required")) or bool(lk.is_required if lk else False),
        "provenance": env.get("provenance") or "direct",
        "evidence_scope": env.get("evidence_scope") or "historical",
        "historical_unverified": bool(env.get("historical_unverified", False)),
        "reconciliation_conflict": bool(env.get("reconciliation_conflict", False)),
        "is_stale": isinstance(case_ver, int) and case_ver != case.version,
        "artifact_ids": env.get("artifact_ids") or [],
        "executed_by": r.executed_by, "duration_ms": r.duration_ms,
        "error_message": r.error_message[:500], "created_at": r.created_at.isoformat(),
    }


class CaseEvidenceService:
    @staticmethod
    def case_history(
        db: Session,
        auth: AuthContext,
        project_id: int,
        case_id: int,
        *,
        limit: int = 50,
        environment_id: int | None = None,
    ) -> dict[str, Any]:
        require_project_role(db, auth, project_id, min_role="viewer")
        case = db.scalar(select(TestCase).where(TestCase.id == case_id, TestCase.project_id == project_id))
        if case is None:
            raise AppError(404, "TEST_CASE_NOT_FOUND", "测试用例不存在")
        links = list(db.scalars(select(TestCaseExecutionLink).where(TestCaseExecutionLink.case_id == case_id)).all())
        link_by_id = {lk.id: lk for lk in links}
        auto_ids = [lk.asset_id for lk in links if lk.asset_type == "automation_test"]
        web_ids = [lk.asset_id for lk in links if lk.asset_type == "web_case"]
        sec_ids = [str(lk.asset_id) for lk in links if lk.asset_type == "security_scan"]
        pipe_ids = [str(lk.asset_id) for lk in links if lk.asset_type == "pipeline"]
        cond = TestResult.case_id == case_id
        if auto_ids:
            cond = cond | TestResult.automation_test_id.in_(auto_ids)
        if web_ids:
            cond = cond | ((TestRun.run_type == "web") & TestResult.case_id.in_(web_ids))
        if sec_ids:
            cond = cond | (
                (TestRun.run_type == "security")
                & (TestResult.metrics_json["asset_type"].astext == "security_scan")
                & TestResult.metrics_json["asset_id"].astext.in_(sec_ids)
            )
        if pipe_ids:
            cond = cond | (
                (TestRun.run_type.in_(["local_pipeline", "pipeline"]))
                & (TestResult.metrics_json["asset_type"].astext == "pipeline")
                & TestResult.metrics_json["asset_id"].astext.in_(pipe_ids)
            )
        stmt = (
            select(TestResult, TestRun.name, TestRun.run_type, TestRun.environment_id)
            .join(TestRun, TestRun.id == TestResult.run_id)
            .where(TestResult.project_id == project_id, cond)
            .order_by(TestResult.id.desc())
            .limit(min(max(limit, 1), 200))
        )
        if environment_id is not None:
            stmt = stmt.where(TestRun.environment_id == environment_id)
        rows = db.execute(stmt).all()
        env_names = _env_names(db, project_id)
        verdict = evaluate_cases_verdicts(
            db, project_id, [case], since=datetime.min.replace(tzinfo=UTC), env_id=environment_id
        )[case_id]
        results_out = [
            _format_history_row(
                r, name, run_type, env_id, project_id=project_id, case=case,
                links=links, link_by_id=link_by_id, env_names=env_names,
            )
            for r, name, run_type, env_id in rows
        ]
        return {
            "case_id": case_id, "case_version": case.version, "environment_id": environment_id,
            "derived_status": verdict.status, "verdict_reason": verdict.reason,
            "has_contradiction": verdict.has_contradiction, "needs_review": verdict.needs_review,
            "current_version_verified": verdict.current_version_verified,
            "coverage_policy": verdict.policy_summary,
            "results": results_out,
        }

    @staticmethod
    def execution_coverage(
        db: Session, auth: AuthContext, project_id: int, *, days: int = 30, environment_id: int | None = None
    ) -> dict[str, Any]:
        require_project_role(db, auth, project_id, min_role="viewer")
        since = datetime.now(UTC) - timedelta(days=max(1, min(days, 365)))
        cases = list(
            db.scalars(
                select(TestCase).where(
                    TestCase.project_id == project_id, TestCase.deleted_at.is_(None), TestCase.archived_at.is_(None)
                )
            ).all()
        )
        total = len(cases)
        verdicts = evaluate_cases_verdicts(db, project_id, cases, since=since, env_id=environment_id)
        executed = [cid for cid, v in verdicts.items() if v.executed]
        passed = sum(1 for cid in executed if verdicts[cid].current_version_verified and verdicts[cid].status == "passed")
        needs_reverify = sum(1 for cid in executed if verdicts[cid].status in {"needs_reverification", "needs_verification"})
        linked = sum(1 for c in cases if c.requirement_id or c.test_point_id)
        approved = sum(1 for c in cases if c.review_status == "approved")
        breakdown = {
            s: sum(1 for cid in executed if verdicts[cid].status == s)
            for s in sorted({verdicts[cid].status for cid in executed})
        }
        return {
            "window_days": days, "since": since.isoformat(), "environment_id": environment_id,
            "denominator": "未删除且未归档的活跃用例（仅当前版本完整覆盖通过计入 verified_pass）",
            "total_cases": total,
            "design_linked_cases": linked, "design_linked_rate": _rate(linked, total),
            "approved_cases": approved, "approved_rate": _rate(approved, total),
            "executed_cases": len(executed), "execution_rate": _rate(len(executed), total),
            "verified_pass_cases": passed, "verified_pass_rate": _rate(passed, total),
            "needs_reverification_cases": needs_reverify,
            "status_breakdown": breakdown,
        }

    @staticmethod
    def execution_summary(db: Session, auth: AuthContext, project_id: int, case_ids: list[int]) -> dict[str, Any]:
        """列表页按当前页用例批量返回绑定数与推导状态（固定次数聚合查询，与页大小无关）。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        ids = list(dict.fromkeys(case_ids))[:200]
        if not ids:
            return {}
        cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id, TestCase.id.in_(ids))).all())
        counts = dict(
            db.execute(
                select(TestCaseExecutionLink.case_id, func.count())
                .where(
                    TestCaseExecutionLink.project_id == project_id,
                    TestCaseExecutionLink.case_id.in_(ids),
                    TestCaseExecutionLink.status == "active",
                )
                .group_by(TestCaseExecutionLink.case_id)
            ).all()
        )
        verdicts = evaluate_cases_verdicts(db, project_id, cases, since=datetime.min.replace(tzinfo=UTC), env_id=None)
        return {
            str(cid): {
                "link_count": counts.get(cid, 0),
                "derived_status": verdicts[cid].status if cid in verdicts else "no_evidence",
                "verdict_reason": verdicts[cid].reason if cid in verdicts else "暂无执行证据",
                "needs_review": verdicts[cid].needs_review if cid in verdicts else False,
                "has_contradiction": verdicts[cid].has_contradiction if cid in verdicts else False,
            }
            for cid in ids
        }
