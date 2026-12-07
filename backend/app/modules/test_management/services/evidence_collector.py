"""多来源用例执行证据查询与版本化归一化收集器（D2：严格绑定版本校验、显式审核与分环境隔离）。"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.execution.evidence_adapter import extract_evidence_envelope
from app.modules.execution.models import TestResult, TestRun
from app.modules.test_management.asset_models import TestCaseEvidenceReview, TestCaseExecutionLink
from app.modules.test_management.models import TestCase
from app.modules.test_management.services.evidence_policy import (
    CaseVerdict,
    LinkPolicySpec,
    NormalizedEvidence,
    evaluate_case_verdict,
)
from app.modules.test_management.services.execution_link_service import AssetSummary, resolve_assets

_SAME_TX_GRACE = timedelta(seconds=3)


def _direct_slot(
    binding_id: Any, provenance: Any, asset_type: Any, asset_id: Any, env_id: int | None
) -> str:
    env_tag = f"env:{env_id}" if env_id is not None else "env:unknown"
    if isinstance(binding_id, int):
        return f"link:{binding_id}:{env_tag}"
    if provenance == "manual":
        return f"manual:{env_tag}"
    if asset_type and asset_id is not None:
        return f"asset:{asset_type}:{asset_id}:{env_tag}"
    return f"direct:{env_tag}"


def _check_direct_staleness(
    case: TestCase,
    case_ver: Any,
    binding_id: Any,
    binding_ver: Any,
    link: TestCaseExecutionLink | None,
    asset_type: Any,
    asset_id: Any,
    asset_rev: str,
    summaries: dict[tuple[str, int], AssetSummary],
) -> tuple[bool, str]:
    if isinstance(case_ver, int) and case_ver != case.version:
        return True, f"证据来自用例 v{case_ver}，当前版本为 v{case.version}，需重新验证"
    if isinstance(binding_id, int):
        if link is None:
            return True, f"原执行绑定 #{binding_id} 已被删除，该历史证据仅保留溯源，不再作为当前验证通过"
        if link.status == "stale":
            return True, f"绑定 #{link.id} 已标记过时，需重新验证"
        if isinstance(binding_ver, int) and binding_ver != link.version:
            return True, f"绑定 #{link.id} 已变更（证据 v{binding_ver} != 当前 v{link.version}），需重新验证"
        if binding_ver is None and link.version > 1:
            return True, f"历史证据缺少绑定版本且绑定 #{link.id} 已更新至 v{link.version}，需重新验证"
    if asset_type and isinstance(asset_id, int):
        summary = summaries.get((str(asset_type), asset_id))
        if summary is not None and not summary.available:
            return True, "关联执行资产已归档、退役或删除，需重新验证"
        cur_rev = summary.revision if summary is not None else ""
        if cur_rev and not asset_rev:
            return True, "历史证据缺少资产修订信息，需重新验证"
        if asset_rev and cur_rev and cur_rev != asset_rev:
            return True, f"关联资产修订已变更（证据 {asset_rev} != 当前 {cur_rev}），需重新验证"
    return False, ""


def _matching_review(
    reviews: list[TestCaseEvidenceReview],
    *,
    case_version: int,
    link: TestCaseExecutionLink | None,
    cur_rev: str,
) -> TestCaseEvidenceReview | None:
    if link is None or not reviews:
        return None
    for rev in reviews:
        if rev.link_id != link.id or rev.link_version != link.version:
            continue
        if rev.case_version != case_version:
            continue
        if cur_rev and rev.asset_revision and rev.asset_revision != cur_rev:
            continue
        return rev
    return None


def _build_direct_evidence(
    res: TestResult,
    run_type: str,
    env_id: int | None,
    case: TestCase,
    link_map: dict[int, TestCaseExecutionLink],
    summaries: dict[tuple[str, int], AssetSummary],
    reviews_by_result: dict[tuple[int, int], list[TestCaseEvidenceReview]],
) -> NormalizedEvidence:
    env = extract_evidence_envelope(
        res.metrics_json, project_id=res.project_id, run_id=res.run_id, run_type=run_type,
        environment_id=env_id, attempt_no=res.attempt_no, is_final=res.is_final,
        executed_at=res.created_at.isoformat(), automation_test_id=res.automation_test_id,
    )
    binding_id = env.get("binding_id")
    binding_ver = env.get("binding_version")
    link = link_map.get(binding_id) if isinstance(binding_id, int) else None
    coverage_role = str(env.get("coverage_role") or "unknown")
    is_required = bool(env.get("is_required", False))
    historical_unverified = bool(env.get("historical_unverified", False))

    asset_type, asset_id = env.get("asset_type"), env.get("asset_id")
    asset_rev = str(env.get("asset_revision") or "")
    case_ver = env.get("case_version")
    cur_rev = summaries[(str(asset_type), int(asset_id))].revision if (
        asset_type and isinstance(asset_id, int) and (str(asset_type), int(asset_id)) in summaries
    ) else ""

    is_stale, stale_reason = _check_direct_staleness(
        case, case_ver, binding_id, binding_ver, link, asset_type, asset_id, asset_rev, summaries
    )
    matched_rev = _matching_review(
        reviews_by_result.get((case.id, res.id), []), case_version=case.version, link=link, cur_rev=cur_rev
    )
    if matched_rev is not None and link is not None and link.status == "active":
        coverage_role = matched_rev.approved_coverage_role
        binding_ver = matched_rev.link_version
        historical_unverified = False
        is_stale, stale_reason = False, ""

    return NormalizedEvidence(
        result_id=res.id, run_id=res.run_id,
        source_slot=_direct_slot(binding_id, env.get("provenance"), asset_type, asset_id, env_id),
        status=res.status, coverage_role=coverage_role, is_required=is_required,
        binding_id=binding_id if isinstance(binding_id, int) else None,
        binding_version=binding_ver if isinstance(binding_ver, int) else None,
        asset_type=asset_type, asset_id=asset_id, asset_revision=asset_rev,
        case_version=case_ver if isinstance(case_ver, int) else None, environment_id=env_id,
        provenance=str(env.get("provenance") or "direct"),
        evidence_scope=str(env.get("evidence_scope") or "historical"),
        attempt_no=res.attempt_no, is_final=res.is_final,
        executed_at=str(env.get("executed_at") or res.created_at.isoformat()),
        historical_unverified=historical_unverified,
        reconciliation_conflict=bool(env.get("reconciliation_conflict", False)),
        is_stale=is_stale, stale_reason=stale_reason,
    )


def _fetch_direct_rows(
    db: Session, project_id: int, case_ids: list[int], since: datetime, env_id: int | None
) -> list[tuple[TestResult, str, int | None]]:
    stmt = (
        select(TestResult, TestRun.run_type, TestRun.environment_id)
        .join(TestRun, TestRun.id == TestResult.run_id)
        .where(
            TestResult.project_id == project_id, TestResult.is_final.is_(True),
            TestResult.case_id.in_(case_ids), TestResult.created_at >= since,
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
            select(TestResult, TestRun.run_type, TestRun.environment_id).join(TestRun, TestRun.id == TestResult.run_id)
            .where(TestResult.project_id == project_id, TestResult.is_final.is_(True), TestResult.automation_test_id.in_(auto_ids), TestResult.created_at >= since)
            .order_by(TestResult.id.desc())
        )
        if env_id is not None:
            stmt = stmt.where(TestRun.environment_id == env_id)
        for res, rt, r_env in db.execute(stmt).all():
            out["automation_test"].setdefault((int(res.automation_test_id), r_env), (res, rt, r_env))
    if web_ids:
        stmt = (
            select(TestResult, TestRun.run_type, TestRun.environment_id).join(TestRun, TestRun.id == TestResult.run_id)
            .where(TestResult.project_id == project_id, TestResult.is_final.is_(True), TestRun.run_type == "web", TestResult.case_id.in_(web_ids), TestResult.created_at >= since)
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
    db: Session, project_id: int, sec_ids: list[int], pipe_ids: list[int], since: datetime, env_id: int | None,
    out: dict[str, dict[tuple[int, int | None], tuple[TestResult, str, int | None]]],
) -> None:
    run_types = (["security"] if sec_ids else []) + (["local_pipeline", "pipeline"] if pipe_ids else [])
    stmt = (
        select(TestResult, TestRun.run_type, TestRun.environment_id).join(TestRun, TestRun.id == TestResult.run_id)
        .where(TestResult.project_id == project_id, TestResult.is_final.is_(True), TestRun.run_type.in_(run_types), TestResult.created_at >= since)
        .order_by(TestResult.id.desc())
    )
    if env_id is not None:
        stmt = stmt.where(TestRun.environment_id == env_id)
    sec_set, pipe_set = set(sec_ids), set(pipe_ids)
    for res, rt, r_env in db.execute(stmt).all():
        env = extract_evidence_envelope(res.metrics_json, project_id=project_id, run_id=res.run_id, run_type=rt, environment_id=r_env)
        aid, atype = env.get("asset_id"), env.get("asset_type")
        if atype == "security_scan" and isinstance(aid, int) and aid in sec_set:
            key = (aid, r_env)
            prev = out["security_scan"].get(key)
            if prev is None or (prev[0].run_id == res.run_id and prev[0].status == "passed" and res.status in {"failed", "error"}):
                out["security_scan"][key] = (res, rt, r_env)
        elif atype == "pipeline" and isinstance(aid, int) and aid in pipe_set:
            out["pipeline"].setdefault((aid, r_env), (res, rt, r_env))


def _resolve_linked_role_and_staleness(
    case: TestCase,
    lk: TestCaseExecutionLink,
    res: TestResult,
    env: dict[str, Any],
    summary: AssetSummary | None,
    matched_rev: TestCaseEvidenceReview | None,
) -> tuple[str, int | None, bool, bool, str]:
    """判定专业/代码资产绑定结果的有效覆盖角色与过时状态，禁止事后改绑定静默提升历史结果。"""
    asset_rev = str(env.get("asset_revision") or "")
    cur_rev = summary.revision if summary is not None else ""
    env_role = str(env.get("coverage_role") or "unknown")
    env_bver = env.get("binding_version")

    if summary is None or not summary.available:
        return env_role, env_bver, False, True, "关联执行资产已归档、退役或删除，需重新验证"
    if lk.status == "stale":
        return env_role, env_bver, False, True, f"绑定 #{lk.id} 已标记过时，需重新验证"

    case_updated_after = bool(
        case.version > 1 and case.updated_at is not None and res.created_at is not None and case.updated_at > res.created_at
    )
    rev_mismatch = bool(cur_rev and asset_rev and asset_rev != cur_rev)
    if case_updated_after:
        return env_role, env_bver, False, True, f"用例已更新至 v{case.version}（晚于关联资产执行时间），需重新验证"
    if rev_mismatch:
        return env_role, env_bver, False, True, f"绑定 #{lk.id} 资产修订已更新（{asset_rev} != {cur_rev}）"

    # 若存在针对该精确结果与当前修订/绑定版本的显式授权审核记录，则采用审核批准角色
    if matched_rev is not None:
        return matched_rev.approved_coverage_role, matched_rev.link_version, False, False, ""

    # 绑定在结果执行后被修改（version > 1 且 updated_at 晚于执行）或执行后才新建绑定 → 禁止静默套用当前 role/version
    link_edited_after = bool(
        lk.version > 1 and lk.updated_at is not None and res.created_at is not None and lk.updated_at > res.created_at
    )
    link_created_after = bool(
        lk.created_at is not None and res.created_at is not None and lk.created_at > (res.created_at + _SAME_TX_GRACE)
    )
    if link_edited_after:
        return (
            env_role if env_role in {"full", "partial"} else "unknown",
            env_bver if isinstance(env_bver, int) else None,
            env_role not in {"full", "partial"},
            True,
            f"绑定 #{lk.id} 在执行后已变更为 v{lk.version}，历史结果不可自动沿用新覆盖角色，需重新执行或显式审核",
        )
    if link_created_after:
        return (
            env_role if env_role in {"full", "partial"} else "unknown",
            None,
            True,
            True,
            f"绑定 #{lk.id} 创建于历史执行之后，历史结果标记为未核验，需重新执行或显式审核",
        )
    if cur_rev and not asset_rev and lk.asset_revision and lk.asset_revision != cur_rev:
        return env_role, None, False, True, f"绑定 #{lk.id} 资产修订已变更（{lk.asset_revision} != {cur_rev}）"
    return lk.coverage_role, lk.version, False, False, ""


def _build_linked_evidence(
    case: TestCase,
    lk: TestCaseExecutionLink,
    res: TestResult,
    run_type: str,
    r_env: int | None,
    summaries: dict[tuple[str, int], AssetSummary],
    reviews_by_result: dict[tuple[int, int], list[TestCaseEvidenceReview]],
) -> NormalizedEvidence:
    env = extract_evidence_envelope(
        res.metrics_json, project_id=res.project_id, run_id=res.run_id, run_type=run_type,
        environment_id=r_env, attempt_no=res.attempt_no, is_final=res.is_final,
        executed_at=res.created_at.isoformat(), automation_test_id=res.automation_test_id,
    )
    summary = summaries.get((lk.asset_type, lk.asset_id))
    cur_rev = summary.revision if summary is not None else ""
    matched_rev = _matching_review(
        reviews_by_result.get((case.id, res.id), []), case_version=case.version, link=lk, cur_rev=cur_rev
    )
    role, b_ver, hist_unverified, is_stale, stale_reason = _resolve_linked_role_and_staleness(
        case, lk, res, env, summary, matched_rev
    )
    scope = str(env.get("evidence_scope") or ("code_test" if lk.asset_type == "automation_test" else "web_ui_case"))
    if lk.asset_type == "pipeline":
        scope, role = "infrastructure_pipeline", "partial"
    elif lk.asset_type == "security_scan" and scope == "security_scan_check":
        role = "partial"
    env_tag = f"env:{r_env}" if r_env is not None else "env:unknown"
    return NormalizedEvidence(
        result_id=res.id, run_id=res.run_id, source_slot=f"link:{lk.id}:{env_tag}",
        status=res.status, coverage_role=role, is_required=lk.is_required,
        binding_id=lk.id, binding_version=b_ver, asset_type=lk.asset_type,
        asset_id=lk.asset_id, asset_revision=str(env.get("asset_revision") or lk.asset_revision or ""),
        case_version=None, environment_id=r_env,
        provenance=str(env.get("provenance") or lk.provenance), evidence_scope=scope,
        attempt_no=res.attempt_no, is_final=res.is_final,
        executed_at=str(env.get("executed_at") or res.created_at.isoformat()),
        historical_unverified=hist_unverified,
        reconciliation_conflict=bool(env.get("reconciliation_conflict", False)),
        is_stale=is_stale, stale_reason=stale_reason,
    )


def evaluate_cases_verdicts(
    db: Session, project_id: int, cases: list[TestCase], *, since: datetime, env_id: int | None
) -> dict[int, CaseVerdict]:
    """批量评估一组用例的聚合裁决（常数次 SQL 查询，无 N+1，严格分环境与版本隔离）。"""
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

    reviews = list(db.scalars(select(TestCaseEvidenceReview).where(
        TestCaseEvidenceReview.project_id == project_id, TestCaseEvidenceReview.case_id.in_(list(case_map))
    ).order_by(TestCaseEvidenceReview.id.desc())).all())
    reviews_by_result: dict[tuple[int, int], list[TestCaseEvidenceReview]] = defaultdict(list)
    for rev in reviews:
        reviews_by_result[(rev.case_id, rev.result_id)].append(rev)

    direct_rows = _fetch_direct_rows(db, project_id, list(case_map), since, env_id)
    linked_sources = _fetch_linked_asset_rows(db, project_id, links, since, env_id)

    asset_pairs: set[tuple[str, int]] = {(lk.asset_type, lk.asset_id) for lk in links}
    for res, _, _ in direct_rows:
        m = res.metrics_json if isinstance(res.metrics_json, dict) else {}
        at, aid = m.get("asset_type"), m.get("asset_id")
        if at and isinstance(aid, int):
            asset_pairs.add((str(at), aid))
    summaries = resolve_assets(db, project_id, list(asset_pairs)) if asset_pairs else {}

    per_case_slots: dict[int, dict[str, NormalizedEvidence]] = defaultdict(dict)
    for res, run_type, r_env in direct_rows:
        case = case_map.get(res.case_id) if res.case_id is not None else None
        if case is not None:
            ev = _build_direct_evidence(res, run_type, r_env, case, link_by_id, summaries, reviews_by_result)
            per_case_slots[case.id].setdefault(ev.source_slot, ev)

    for cid, case_links in links_by_case.items():
        case_obj = case_map[cid]
        for lk in case_links:
            src_map = linked_sources.get(lk.asset_type) or {}
            for (aid, _), (res, run_type, r_env) in src_map.items():
                if aid == lk.asset_id:
                    ev = _build_linked_evidence(case_obj, lk, res, run_type, r_env, summaries, reviews_by_result)
                    per_case_slots[cid].setdefault(ev.source_slot, ev)

    return {
        cid: evaluate_case_verdict(
            case_version=case.version,
            active_links=[
                LinkPolicySpec(
                    link_id=lk.id, asset_type=lk.asset_type, asset_id=lk.asset_id, asset_revision=lk.asset_revision,
                    coverage_role=lk.coverage_role, is_required=lk.is_required, status=lk.status, provenance=lk.provenance, version=lk.version,
                )
                for lk in links_by_case.get(cid, [])
            ],
            evidence_items=list(per_case_slots.get(cid, {}).values()),
            environment_filter=env_id,
        )
        for cid, case in case_map.items()
    }
