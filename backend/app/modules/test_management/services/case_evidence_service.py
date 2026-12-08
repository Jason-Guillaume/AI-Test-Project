"""用例执行证据与覆盖口径对外门面服务（D2 / C0 / C3 / C6 唯一聚合入口）。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.api_testing.models import ApiDefinition
from app.modules.execution.evidence_adapter import extract_evidence_envelope
from app.modules.execution.models import TestResult, TestRun
from app.modules.projects.models import Environment
from app.modules.test_management.asset_models import TestCaseExecutionLink
from app.modules.test_management.models import TestCase
from app.modules.test_management.services.evidence_collector import evaluate_cases_verdicts
from app.modules.test_management.services.evidence_policy import NormalizedEvidence


def _rate(num: int, den: int) -> float | None:
    return round(num * 100 / den, 2) if den else None


def _resolve_linked_apis(db: Session, project_id: int, cases: list[TestCase]) -> dict[int, dict[str, Any]]:
    """批量解析当前页用例关联的主接口（优先直连 api_definition_id，其次首条活跃接口绑定），固定 2 条 SQL。"""
    case_ids = [c.id for c in cases]
    if not case_ids:
        return {}
    case_to_api: dict[int, int] = {c.id: c.api_definition_id for c in cases if c.api_definition_id is not None}
    missing = [cid for cid in case_ids if cid not in case_to_api]
    if missing:
        link_rows = db.execute(
            select(TestCaseExecutionLink.case_id, TestCaseExecutionLink.asset_id)
            .where(
                TestCaseExecutionLink.project_id == project_id,
                TestCaseExecutionLink.case_id.in_(missing),
                TestCaseExecutionLink.asset_type == "api_definition",
                TestCaseExecutionLink.status == "active",
            )
            .order_by(TestCaseExecutionLink.id.asc())
        ).all()
        for cid, aid in link_rows:
            case_to_api.setdefault(cid, aid)
    if not case_to_api:
        return {}
    api_rows = db.execute(
        select(ApiDefinition.id, ApiDefinition.method, ApiDefinition.path, ApiDefinition.name).where(
            ApiDefinition.project_id == project_id,
            ApiDefinition.id.in_(list(set(case_to_api.values()))),
            ApiDefinition.deleted_at.is_(None),
        )
    ).all()
    api_map = {r[0]: {"id": r[0], "method": r[1], "path": r[2], "name": r[3]} for r in api_rows}
    return {cid: api_map[aid] for cid, aid in case_to_api.items() if aid in api_map}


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
    ev_by_result: dict[int, NormalizedEvidence],
    env_names: dict[int, str],
) -> dict[str, Any]:
    env = extract_evidence_envelope(
        r.metrics_json, project_id=project_id, run_id=r.run_id, run_type=run_type,
        environment_id=env_id, attempt_no=r.attempt_no, is_final=r.is_final,
        executed_at=r.created_at.isoformat(), automation_test_id=r.automation_test_id,
    )
    norm = ev_by_result.get(r.id)
    case_ver = norm.case_version if norm is not None else env.get("case_version")
    role = norm.coverage_role if norm is not None else str(env.get("coverage_role") or "unknown")
    binding_id = norm.binding_id if norm is not None else env.get("binding_id")
    binding_ver = norm.binding_version if norm is not None else env.get("binding_version")
    is_required = norm.is_required if norm is not None else bool(env.get("is_required", False))
    is_stale = norm.is_stale if norm is not None else (isinstance(case_ver, int) and case_ver != case.version)
    stale_reason = norm.stale_reason if norm is not None else ""
    hist_unverified = norm.historical_unverified if norm is not None else bool(env.get("historical_unverified", False))
    return {
        "result_id": r.id, "run_id": r.run_id, "run_name": name, "run_type": run_type,
        "environment_id": env_id, "environment_name": env_names.get(env_id, "") if env_id is not None else "",
        "status": r.status, "is_final": r.is_final, "attempt_no": r.attempt_no,
        "automation_test_id": r.automation_test_id,
        "case_version": case_ver, "binding_id": binding_id, "binding_version": binding_ver,
        "asset_type": norm.asset_type if norm is not None else env.get("asset_type"),
        "asset_id": norm.asset_id if norm is not None else env.get("asset_id"),
        "asset_revision": norm.asset_revision if norm is not None else str(env.get("asset_revision") or ""),
        "coverage_role": role or "unknown", "is_required": is_required,
        "provenance": norm.provenance if norm is not None else (env.get("provenance") or "direct"),
        "evidence_scope": norm.evidence_scope if norm is not None else (env.get("evidence_scope") or "historical"),
        "historical_unverified": hist_unverified,
        "reconciliation_conflict": bool(env.get("reconciliation_conflict", False)),
        "is_stale": is_stale, "stale_reason": stale_reason,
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
        ev_by_result = {ev.result_id: ev for ev in verdict.evidence_items}
        results_out = [
            _format_history_row(
                r, name, run_type, env_id, project_id=project_id, case=case,
                ev_by_result=ev_by_result, env_names=env_names,
            )
            for r, name, run_type, env_id in rows
        ]
        env_verdicts_out = [
            {
                "environment_id": ev.environment_id, "environment_key": ev.environment_key,
                "environment_name": env_names.get(ev.environment_id, "") if ev.environment_id is not None else "未指定环境",
                "status": ev.status, "reason": ev.reason, "current_version_verified": ev.current_version_verified,
                "has_contradiction": ev.has_contradiction, "needs_review": ev.needs_review,
                "executed": ev.executed, "latest_run_id": ev.latest_run_id, "evidence_count": ev.evidence_count,
            }
            for ev in verdict.environment_verdicts
        ]
        return {
            "case_id": case_id, "case_version": case.version, "environment_id": environment_id,
            "derived_status": verdict.status, "verdict_reason": verdict.reason,
            "has_contradiction": verdict.has_contradiction, "needs_review": verdict.needs_review,
            "current_version_verified": verdict.current_version_verified,
            "coverage_policy": verdict.policy_summary,
            "environment_verdicts": env_verdicts_out,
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
            "denominator": "未删除且未归档的活跃用例（仅分环境独立完整覆盖通过计入 verified_pass）",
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
        linked_apis = _resolve_linked_apis(db, project_id, cases)
        verdicts = evaluate_cases_verdicts(db, project_id, cases, since=datetime.min.replace(tzinfo=UTC), env_id=None)
        return {
            str(cid): {
                "link_count": counts.get(cid, 0),
                "linked_api": linked_apis.get(cid),
                "derived_status": verdicts[cid].status if cid in verdicts else "no_evidence",
                "verdict_reason": verdicts[cid].reason if cid in verdicts else "暂无执行证据",
                "needs_review": verdicts[cid].needs_review if cid in verdicts else False,
                "has_contradiction": verdicts[cid].has_contradiction if cid in verdicts else False,
                "environment_verdict_count": len(verdicts[cid].environment_verdicts) if cid in verdicts else 0,
            }
            for cid in ids
        }
