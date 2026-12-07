"""多来源用例执行证据查询与归一化收集器（直接执行、代码自动化、Web UI 与安全扫描）。"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.execution.evidence_adapter import extract_evidence_envelope
from app.modules.execution.models import TestResult, TestRun
from app.modules.test_management.asset_models import TestCaseExecutionLink
from app.modules.test_management.models import TestCase
from app.modules.test_management.services.evidence_policy import (
    CaseVerdict,
    LinkPolicySpec,
    NormalizedEvidence,
    evaluate_case_verdict,
)
from app.modules.test_management.services.execution_link_service import resolve_assets


def _direct_slot(
    binding_id: Any, provenance: Any, asset_type: Any, asset_id: Any, env_id: int | None
) -> str:
    env_tag = f"env:{env_id}" if env_id is not None else "env:none"
    if isinstance(binding_id, int):
        return f"link:{binding_id}:{env_tag}"
    if provenance == "manual":
        return f"manual:{env_tag}"
    if asset_type and asset_id is not None:
        return f"asset:{asset_type}:{asset_id}:{env_tag}"
    return f"direct:{env_tag}"


def _check_staleness(
    case: TestCase,
    case_ver: Any,
    link: TestCaseExecutionLink | None,
    asset_type: Any,
    asset_id: Any,
    asset_rev: str,
    asset_revs: dict[tuple[str, int], str],
) -> tuple[bool, str]:
    if isinstance(case_ver, int) and case_ver != case.version:
        return True, f"证据来自用例 v{case_ver}，当前版本为 v{case.version}，需重新验证"
    if link is not None and link.status == "stale":
        return True, f"绑定 #{link.id} 已标记过时，需重新验证"
    if asset_type and isinstance(asset_id, int) and asset_rev:
        cur_rev = asset_revs.get((str(asset_type), asset_id), "")
        if cur_rev and cur_rev != asset_rev:
            return True, f"关联资产修订已变更（证据 {asset_rev} != 当前 {cur_rev}），需重新验证"
    return False, ""


def _build_direct_evidence(
    res: TestResult,
    run_type: str,
    env_id: int | None,
    case: TestCase,
    link_map: dict[int, TestCaseExecutionLink],
    asset_revs: dict[tuple[str, int], str],
) -> NormalizedEvidence:
    env = extract_evidence_envelope(
        res.metrics_json,
        project_id=res.project_id,
        run_id=res.run_id,
        run_type=run_type,
        environment_id=env_id,
        attempt_no=res.attempt_no,
        is_final=res.is_final,
        executed_at=res.created_at.isoformat(),
        automation_test_id=res.automation_test_id,
    )
    binding_id = env.get("binding_id")
    link = link_map.get(binding_id) if isinstance(binding_id, int) else None
    has_envelope = isinstance((res.metrics_json or {}).get("evidence"), dict)
    coverage_role = str(env.get("coverage_role") or "unknown")
    is_required = bool(env.get("is_required", False))
    if not has_envelope and link is not None and coverage_role == "unknown":
        coverage_role = link.coverage_role
        is_required = link.is_required

    asset_type, asset_id = env.get("asset_type"), env.get("asset_id")
    asset_rev = str(env.get("asset_revision") or "")
    case_ver = env.get("case_version")
    is_stale, stale_reason = _check_staleness(case, case_ver, link, asset_type, asset_id, asset_rev, asset_revs)
    return NormalizedEvidence(
        result_id=res.id,
        run_id=res.run_id,
        source_slot=_direct_slot(binding_id, env.get("provenance"), asset_type, asset_id, env_id),
        status=res.status,
        coverage_role=coverage_role,
        is_required=is_required,
        binding_id=binding_id if isinstance(binding_id, int) else None,
        binding_version=env.get("binding_version"),
        asset_type=asset_type,
        asset_id=asset_id,
        asset_revision=asset_rev,
        case_version=case_ver if isinstance(case_ver, int) else None,
        environment_id=env_id,
        provenance=str(env.get("provenance") or "direct"),
        evidence_scope=str(env.get("evidence_scope") or "historical"),
        attempt_no=res.attempt_no,
        is_final=res.is_final,
        executed_at=str(env.get("executed_at") or res.created_at.isoformat()),
        historical_unverified=bool(env.get("historical_unverified", False)),
        reconciliation_conflict=bool(env.get("reconciliation_conflict", False)),
        is_stale=is_stale,
        stale_reason=stale_reason,
    )


def _fetch_direct_rows(
    db: Session, project_id: int, case_ids: list[int], since: datetime, env_id: int | None
) -> list[tuple[TestResult, str, int | None]]:
    stmt = (
        select(TestResult, TestRun.run_type, TestRun.environment_id)
        .join(TestRun, TestRun.id == TestResult.run_id)
        .where(
            TestResult.project_id == project_id,
            TestResult.is_final.is_(True),
            TestResult.case_id.in_(case_ids),
            TestResult.created_at >= since,
        )
        .order_by(TestResult.id.desc())
    )
    if env_id is not None:
        stmt = stmt.where(TestRun.environment_id == env_id)
    return list(db.execute(stmt).all())


def _fetch_linked_asset_rows(
    db: Session, project_id: int, links: list[TestCaseExecutionLink], since: datetime, env_id: int | None
) -> dict[str, dict[tuple[int, int | None], tuple[TestResult, str, int | None]]]:
    auto_ids = list({lk.asset_id for lk in links if lk.asset_type == "automation_test"})
    web_ids = list({lk.asset_id for lk in links if lk.asset_type == "web_case"})
    sec_ids = list({lk.asset_id for lk in links if lk.asset_type == "security_scan"})
    pipe_ids = list({lk.asset_id for lk in links if lk.asset_type == "pipeline"})
    out: dict[str, dict[tuple[int, int | None], tuple[TestResult, str, int | None]]] = {
        "automation_test": {}, "web_case": {}, "security_scan": {}, "pipeline": {},
    }
    if auto_ids:
        stmt = (
            select(TestResult, TestRun.run_type, TestRun.environment_id)
            .join(TestRun, TestRun.id == TestResult.run_id)
            .where(
                TestResult.project_id == project_id, TestResult.is_final.is_(True),
                TestResult.automation_test_id.in_(auto_ids), TestResult.created_at >= since,
            )
            .order_by(TestResult.id.desc())
        )
        if env_id is not None:
            stmt = stmt.where(TestRun.environment_id == env_id)
        for res, rt, r_env in db.execute(stmt).all():
            out["automation_test"].setdefault((int(res.automation_test_id), r_env), (res, rt, r_env))
    if web_ids:
        stmt = (
            select(TestResult, TestRun.run_type, TestRun.environment_id)
            .join(TestRun, TestRun.id == TestResult.run_id)
            .where(
                TestResult.project_id == project_id, TestResult.is_final.is_(True),
                TestRun.run_type == "web", TestResult.case_id.in_(web_ids), TestResult.created_at >= since,
            )
            .order_by(TestResult.id.desc())
        )
        if env_id is not None:
            stmt = stmt.where(TestRun.environment_id == env_id)
        for res, rt, r_env in db.execute(stmt).all():
            out["web_case"].setdefault((int(res.case_id), r_env), (res, rt, r_env))
    if sec_ids or pipe_ids:
        _collect_scoped_envelope_rows(db, project_id, sec_ids, pipe_ids, since, env_id, out)
    return out


def _collect_scoped_envelope_rows(
    db: Session,
    project_id: int,
    sec_ids: list[int],
    pipe_ids: list[int],
    since: datetime,
    env_id: int | None,
    out: dict[str, dict[tuple[int, int | None], tuple[TestResult, str, int | None]]],
) -> None:
    run_types = []
    if sec_ids:
        run_types.append("security")
    if pipe_ids:
        run_types.extend(["local_pipeline", "pipeline"])
    stmt = (
        select(TestResult, TestRun.run_type, TestRun.environment_id)
        .join(TestRun, TestRun.id == TestResult.run_id)
        .where(
            TestResult.project_id == project_id, TestResult.is_final.is_(True),
            TestRun.run_type.in_(run_types), TestResult.created_at >= since,
        )
        .order_by(TestResult.id.desc())
    )
    if env_id is not None:
        stmt = stmt.where(TestRun.environment_id == env_id)
    sec_set, pipe_set = set(sec_ids), set(pipe_ids)
    for res, rt, r_env in db.execute(stmt).all():
        env = extract_evidence_envelope(res.metrics_json, project_id=project_id, run_id=res.run_id, run_type=rt, environment_id=r_env)
        aid = env.get("asset_id")
        atype = env.get("asset_type")
        if atype == "security_scan" and isinstance(aid, int) and aid in sec_set:
            # 同一安全扫描运行包含多项检查，若有任意检查失败则优先保留失败证据
            key = (aid, r_env)
            prev = out["security_scan"].get(key)
            if prev is None or (prev[0].run_id == res.run_id and prev[0].status == "passed" and res.status in {"failed", "error"}):
                out["security_scan"][key] = (res, rt, r_env)
        elif atype == "pipeline" and isinstance(aid, int) and aid in pipe_set:
            out["pipeline"].setdefault((aid, r_env), (res, rt, r_env))


def _build_linked_evidence(
    case: TestCase,
    lk: TestCaseExecutionLink,
    res: TestResult,
    run_type: str,
    r_env: int | None,
    asset_revs: dict[tuple[str, int], str],
) -> NormalizedEvidence:
    env = extract_evidence_envelope(
        res.metrics_json, project_id=res.project_id, run_id=res.run_id, run_type=run_type,
        environment_id=r_env, attempt_no=res.attempt_no, is_final=res.is_final,
        executed_at=res.created_at.isoformat(), automation_test_id=res.automation_test_id,
    )
    asset_rev = str(env.get("asset_revision") or lk.asset_revision or "")
    cur_rev = asset_revs.get((lk.asset_type, lk.asset_id), "")
    case_updated_after = bool(
        case.version > 1 and case.updated_at is not None and res.created_at is not None and case.updated_at > res.created_at
    )
    is_stale = lk.status == "stale" or bool(asset_rev and cur_rev and asset_rev != cur_rev) or case_updated_after
    if case_updated_after:
        stale_reason = f"用例已更新至 v{case.version}（晚于关联资产执行时间），需重新验证"
    elif is_stale:
        stale_reason = f"绑定 #{lk.id} 资产修订已更新（{asset_rev} != {cur_rev}）"
    else:
        stale_reason = ""
    scope = str(env.get("evidence_scope") or ("code_test" if lk.asset_type == "automation_test" else "web_ui_case"))
    if lk.asset_type == "pipeline":
        scope = "infrastructure_pipeline"
        role = "partial"
    elif lk.asset_type == "security_scan" and scope == "security_scan_check":
        role = "partial"
    else:
        role = lk.coverage_role
    return NormalizedEvidence(
        result_id=res.id, run_id=res.run_id, source_slot=f"link:{lk.id}:env:{r_env}",
        status=res.status, coverage_role=role, is_required=lk.is_required,
        binding_id=lk.id, binding_version=lk.version, asset_type=lk.asset_type,
        asset_id=lk.asset_id, asset_revision=asset_rev, case_version=None, environment_id=r_env,
        provenance=str(env.get("provenance") or lk.provenance), evidence_scope=scope,
        attempt_no=res.attempt_no, is_final=res.is_final,
        executed_at=str(env.get("executed_at") or res.created_at.isoformat()),
        historical_unverified=False, reconciliation_conflict=bool(env.get("reconciliation_conflict", False)),
        is_stale=is_stale, stale_reason=stale_reason,
    )


def evaluate_cases_verdicts(
    db: Session, project_id: int, cases: list[TestCase], *, since: datetime, env_id: int | None
) -> dict[int, CaseVerdict]:
    """批量评估一组用例的聚合裁决（常数次 SQL 查询，无 N+1）。"""
    if not cases:
        return {}
    case_map = {c.id: c for c in cases}
    links = list(db.scalars(select(TestCaseExecutionLink).where(
        TestCaseExecutionLink.project_id == project_id, TestCaseExecutionLink.case_id.in_(list(case_map))
    )).all())
    links_by_case: dict[int, list[TestCaseExecutionLink]] = defaultdict(list)
    link_by_id = {lk.id: lk for lk in links}
    for lk in links:
        links_by_case[lk.case_id].append(lk)

    summaries = resolve_assets(db, project_id, [(lk.asset_type, lk.asset_id) for lk in links]) if links else {}
    asset_revs = {k: s.revision for k, s in summaries.items()}
    direct_rows = _fetch_direct_rows(db, project_id, list(case_map), since, env_id)
    linked_sources = _fetch_linked_asset_rows(db, project_id, links, since, env_id)

    per_case_slots: dict[int, dict[str, NormalizedEvidence]] = defaultdict(dict)
    for res, run_type, r_env in direct_rows:
        case = case_map.get(res.case_id) if res.case_id is not None else None
        if case is not None:
            ev = _build_direct_evidence(res, run_type, r_env, case, link_by_id, asset_revs)
            per_case_slots[case.id].setdefault(ev.source_slot, ev)

    for cid, case_links in links_by_case.items():
        case_obj = case_map[cid]
        for lk in case_links:
            src_map = linked_sources.get(lk.asset_type) or {}
            for (aid, _), (res, run_type, r_env) in src_map.items():
                if aid == lk.asset_id:
                    ev = _build_linked_evidence(case_obj, lk, res, run_type, r_env, asset_revs)
                    per_case_slots[cid].setdefault(ev.source_slot, ev)

    return {
        cid: evaluate_case_verdict(
            case_version=case.version,
            active_links=[
                LinkPolicySpec(
                    link_id=lk.id, asset_type=lk.asset_type, asset_id=lk.asset_id,
                    asset_revision=lk.asset_revision, coverage_role=lk.coverage_role,
                    is_required=lk.is_required, status=lk.status, provenance=lk.provenance,
                )
                for lk in links_by_case.get(cid, [])
            ],
            evidence_items=list(per_case_slots.get(cid, {}).values()),
        )
        for cid, case in case_map.items()
    }
