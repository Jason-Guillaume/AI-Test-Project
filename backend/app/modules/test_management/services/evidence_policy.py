"""用例执行证据聚合与分环境业务裁决策略引擎（D2 / C0 / C3 / C6 唯一权威口径）。

核心原则：
1. 作业生命周期（Job）与测试裁决（TestResult / TestRun）和业务用例验证状态严格解耦；
2. 先按环境分桶（未知/未指定环境独立为 env:unknown 桶，不可替代任意命名环境），再在各环境内独立校验全部必选绑定与来源槽位；
3. 未指定环境筛选时，对各环境独立裁决后再汇总，绝不跨环境拼凑不同必选绑定的通过证据形成虚假 passed；
4. 仅部分覆盖（partial）证据绝不产生完整通过（passed）；
5. 相互矛盾的有效证据保留并按失败/待复核处理，绝不静默挑取乐观结果；
6. 用例版本、绑定版本/存在性或资产修订变更时标为 needs_reverification，历史证据保留不篡改。
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

NON_EVIDENCE_STATUSES = frozenset({"unexecuted", "cancelled", "pending", "not_run", "skipped"})
FAIL_STATUSES = frozenset({"failed", "error"})


@dataclass(frozen=True, slots=True)
class LinkPolicySpec:
    """用例当前活跃执行绑定策略快照。"""

    link_id: int
    asset_type: str
    asset_id: int
    asset_revision: str
    coverage_role: str  # full / partial
    is_required: bool
    status: str  # active / stale
    provenance: str  # manual / migrated / label
    version: int = 1


@dataclass(frozen=True, slots=True)
class NormalizedEvidence:
    """单条已归一化且经来源去重的最终执行证据。"""

    result_id: int
    run_id: int
    source_slot: str  # 唯一来源槽位（如 link:12:env:1 / manual:env:none）
    status: str
    coverage_role: str  # full / partial / unknown
    is_required: bool
    binding_id: int | None
    binding_version: int | None
    asset_type: str | None
    asset_id: int | None
    asset_revision: str
    case_version: int | None
    environment_id: int | None
    provenance: str
    evidence_scope: str
    attempt_no: int
    is_final: bool
    executed_at: str
    historical_unverified: bool = False
    reconciliation_conflict: bool = False
    is_stale: bool = False
    stale_reason: str = ""
    policy_note: str = ""


@dataclass(slots=True)
class EnvironmentVerdict:
    """单个环境桶内的独立业务裁决结果。"""

    environment_id: int | None
    environment_key: str  # env:<id> 或 env:unknown
    status: str
    reason: str
    current_version_verified: bool = False
    has_contradiction: bool = False
    needs_review: bool = False
    executed: bool = False
    latest_run_id: int | None = None
    evidence_count: int = 0


@dataclass(slots=True)
class CaseVerdict:
    """业务用例聚合裁决结果（后端单一真相源，前后端共享展示）。"""

    status: str
    reason: str
    policy_summary: str
    has_contradiction: bool = False
    needs_review: bool = False
    current_version_verified: bool = False
    executed: bool = False
    latest_run_id: int | None = None
    evidence_items: list[NormalizedEvidence] = field(default_factory=list)
    environment_verdicts: list[EnvironmentVerdict] = field(default_factory=list)


_POLICY_SUMMARY = (
    "先按环境独立隔离再校验全部必选绑定与完整覆盖证据；绝不跨环境拼凑通过；"
    "仅部分覆盖判为 partial_evidence；绑定/用例/资产变更后历史证据判为 needs_reverification；矛盾证据保留复核"
)


def _is_non_proving_scope(ev: NormalizedEvidence) -> bool:
    if ev.evidence_scope == "infrastructure_pipeline":
        return True
    return ev.evidence_scope == "security_scan_check" and ev.coverage_role != "full"


def _effective_role(ev: NormalizedEvidence) -> str:
    if ev.historical_unverified or ev.reconciliation_conflict:
        return "unknown"
    if _is_non_proving_scope(ev):
        return "partial"
    return ev.coverage_role if ev.coverage_role in {"full", "partial"} else "unknown"


def _classify_required_evidence(
    ev: NormalizedEvidence | None,
    *,
    label: str,
    link_stale: bool,
    missing_reasons: list[str],
    failed_items: list[NormalizedEvidence],
    blocked_items: list[NormalizedEvidence],
    passed_items: list[NormalizedEvidence],
) -> None:
    if ev is None or ev.status in NON_EVIDENCE_STATUSES:
        missing_reasons.append(f"{label}缺少有效执行证据")
        return
    if ev.reconciliation_conflict:
        missing_reasons.append(f"{label}存在结果对账冲突")
        return
    if ev.historical_unverified:
        missing_reasons.append(ev.stale_reason or f"{label}仅有未核验历史证据")
        return
    if ev.is_stale or link_stale:
        missing_reasons.append(ev.stale_reason or f"{label}证据已过时")
        return
    if ev.status in FAIL_STATUSES:
        failed_items.append(ev)
    elif ev.status == "blocked":
        blocked_items.append(ev)
    elif ev.status == "passed":
        passed_items.append(ev)


def _evaluate_required_slots(
    required_links: list[LinkPolicySpec],
    by_link: dict[int, NormalizedEvidence],
    required_direct: list[NormalizedEvidence],
) -> tuple[str | None, str, bool]:
    missing_reasons: list[str] = []
    failed_items: list[NormalizedEvidence] = []
    blocked_items: list[NormalizedEvidence] = []
    passed_items: list[NormalizedEvidence] = []

    checked_link_ids: set[int] = set()
    for lk in required_links:
        checked_link_ids.add(lk.link_id)
        _classify_required_evidence(
            by_link.get(lk.link_id),
            label=f"必选绑定 #{lk.link_id}（{lk.asset_type}）",
            link_stale=lk.status == "stale",
            missing_reasons=missing_reasons,
            failed_items=failed_items,
            blocked_items=blocked_items,
            passed_items=passed_items,
        )

    for ev in required_direct:
        if ev.binding_id in checked_link_ids or ev.is_stale:
            continue
        _classify_required_evidence(
            ev,
            label=f"必选证据 #{ev.result_id}",
            link_stale=False,
            missing_reasons=missing_reasons,
            failed_items=failed_items,
            blocked_items=blocked_items,
            passed_items=passed_items,
        )

    if failed_items:
        contradictory = bool(passed_items)
        msg = "必选绑定存在失败证据（已保留全部通过与失败记录待复核）" if contradictory else "必选绑定执行失败"
        return "failed", msg, contradictory
    if blocked_items:
        return "blocked", "必选绑定处于阻塞状态", False
    if missing_reasons:
        return "needs_verification", "；".join(missing_reasons[:3]), False
    return None, "", False


def _detect_contradiction(valid_items: list[NormalizedEvidence]) -> bool:
    has_pass = any(ev.status == "passed" for ev in valid_items)
    has_fail = any(ev.status in FAIL_STATUSES for ev in valid_items)
    has_conflict = any(ev.reconciliation_conflict for ev in valid_items)
    return (has_pass and has_fail) or has_conflict


def _resolve_non_required_verdict(
    valid_items: list[NormalizedEvidence],
    stale_items: list[NormalizedEvidence],
    has_required_links: bool,
) -> tuple[str, str, bool]:
    full_valid = [ev for ev in valid_items if _effective_role(ev) == "full"]
    partial_valid = [ev for ev in valid_items if _effective_role(ev) == "partial"]
    historical_only = [ev for ev in valid_items if ev.historical_unverified]

    if any(ev.status in FAIL_STATUSES for ev in full_valid):
        return "failed", "完整覆盖证据执行失败", False
    if any(ev.status == "blocked" for ev in full_valid):
        return "blocked", "完整覆盖证据处于阻塞状态", False
    if any(ev.status == "passed" for ev in full_valid):
        if has_required_links:
            return "passed", "全部必选绑定与完整覆盖策略验证通过", True
        return "passed", "依据已记录的独立完整覆盖策略验证通过", True

    if any(ev.status in FAIL_STATUSES for ev in partial_valid):
        return "failed", "部分覆盖绑定执行失败", False
    if any(ev.status == "blocked" for ev in partial_valid):
        return "blocked", "部分覆盖绑定处于阻塞状态", False

    if any(ev.status == "passed" for ev in stale_items):
        reasons = [ev.stale_reason for ev in stale_items if ev.stale_reason]
        return "needs_reverification", reasons[0] if reasons else "历史版本已通过，当前版本需重新验证", False
    if partial_valid:
        return "partial_evidence", "仅有部分覆盖证据通过，不足以判定业务用例完整通过", False
    if historical_only or any(ev.historical_unverified for ev in stale_items):
        reasons = [ev.stale_reason for ev in stale_items if ev.stale_reason]
        return "historical_unverified", reasons[0] if reasons else "仅有缺少覆盖角色或版本信息的历史证据，未验证通过", False
    return "not_verified", "所选目标均未执行、已跳过或已取消，尚未验证", False


def _evaluate_env_bucket(
    *,
    env_id: int | None,
    active_links: list[LinkPolicySpec],
    env_items: list[NormalizedEvidence],
) -> EnvironmentVerdict:
    env_key = f"env:{env_id}" if env_id is not None else "env:unknown"
    latest_run = max((ev.run_id for ev in env_items), default=None)
    executed_items = [ev for ev in env_items if ev.status not in NON_EVIDENCE_STATUSES]
    if not executed_items:
        return EnvironmentVerdict(
            environment_id=env_id, environment_key=env_key, status="not_verified",
            reason="当前环境下所有目标均未执行、已取消或已跳过，尚未验证",
            executed=False, latest_run_id=latest_run, evidence_count=len(env_items),
        )

    valid_current = [ev for ev in executed_items if not ev.is_stale]
    stale_items = [ev for ev in executed_items if ev.is_stale]
    required_links = [lk for lk in active_links if lk.is_required]
    by_link = {ev.binding_id: ev for ev in env_items if ev.binding_id is not None}
    required_direct = [ev for ev in env_items if ev.is_required and not ev.is_stale]

    if required_links or required_direct:
        req_status, req_reason, req_contradiction = _evaluate_required_slots(required_links, by_link, required_direct)
        if req_status is not None:
            return EnvironmentVerdict(
                environment_id=env_id, environment_key=env_key, status=req_status, reason=req_reason,
                has_contradiction=req_contradiction,
                needs_review=req_contradiction or req_status == "needs_verification",
                current_version_verified=False, executed=True, latest_run_id=latest_run, evidence_count=len(env_items),
            )

    if _detect_contradiction(valid_current):
        has_conflict = any(ev.reconciliation_conflict for ev in valid_current)
        reason = (
            "存在结果对账冲突（如 JUnit 与 Allure 结论不一致），禁止判定完整通过，请复核"
            if has_conflict
            else "同一环境范围内存在相互矛盾的有效执行证据（部分通过、部分失败），已按失败保留全部结果待复核"
        )
        return EnvironmentVerdict(
            environment_id=env_id, environment_key=env_key, status="failed", reason=reason,
            has_contradiction=True, needs_review=True, current_version_verified=False,
            executed=True, latest_run_id=latest_run, evidence_count=len(env_items),
        )

    status, reason, verified = _resolve_non_required_verdict(
        valid_current, stale_items, bool(required_links or required_direct)
    )
    return EnvironmentVerdict(
        environment_id=env_id, environment_key=env_key, status=status, reason=reason,
        needs_review=status in {"needs_verification", "needs_reverification", "historical_unverified"},
        current_version_verified=verified, executed=True, latest_run_id=latest_run, evidence_count=len(env_items),
    )


def _aggregate_environment_verdicts(
    env_verdicts: list[EnvironmentVerdict],
    evidence_items: list[NormalizedEvidence],
    latest_run_id: int | None,
) -> CaseVerdict:
    """未指定环境筛选时，基于各环境独立裁决汇总总览，绝不跨环境合成虚假通过。"""
    if len(env_verdicts) == 1:
        only = env_verdicts[0]
        return CaseVerdict(
            status=only.status, reason=only.reason, policy_summary=_POLICY_SUMMARY,
            has_contradiction=only.has_contradiction, needs_review=only.needs_review,
            current_version_verified=only.current_version_verified, executed=only.executed,
            latest_run_id=latest_run_id, evidence_items=evidence_items, environment_verdicts=env_verdicts,
        )

    statuses = [v.status for v in env_verdicts]
    executed = any(v.executed for v in env_verdicts)
    has_contra = any(v.has_contradiction for v in env_verdicts) or (
        "passed" in statuses and "failed" in statuses
    )
    summary_parts = [f"{v.environment_key}={v.status}" for v in env_verdicts]
    detail = "，".join(summary_parts)

    if "failed" in statuses:
        return CaseVerdict(
            status="failed", reason=f"部分环境执行失败（{detail}），已保留各环境明细待复核",
            policy_summary=_POLICY_SUMMARY, has_contradiction=has_contra, needs_review=True,
            current_version_verified=False, executed=executed, latest_run_id=latest_run_id,
            evidence_items=evidence_items, environment_verdicts=env_verdicts,
        )
    if "blocked" in statuses:
        return CaseVerdict(
            status="blocked", reason=f"部分环境处于阻塞状态（{detail}）",
            policy_summary=_POLICY_SUMMARY, has_contradiction=has_contra, needs_review=True,
            current_version_verified=False, executed=executed, latest_run_id=latest_run_id,
            evidence_items=evidence_items, environment_verdicts=env_verdicts,
        )
    if all(v.status == "passed" and v.current_version_verified for v in env_verdicts):
        return CaseVerdict(
            status="passed", reason=f"全部有证据环境均独立验证通过（{detail}）",
            policy_summary=_POLICY_SUMMARY, has_contradiction=False, needs_review=False,
            current_version_verified=True, executed=executed, latest_run_id=latest_run_id,
            evidence_items=evidence_items, environment_verdicts=env_verdicts,
        )
    for target_status, msg in (
        ("needs_verification", f"不同环境各自存在未补齐的必选覆盖，禁止跨环境拼凑通过（{detail}）"),
        ("needs_reverification", f"存在环境证据已过时需重新验证（{detail}）"),
        ("partial_evidence", f"仅存在部分覆盖证据，尚无环境独立完整通过（{detail}）"),
        ("historical_unverified", f"存在未核验历史证据（{detail}）"),
    ):
        if target_status in statuses:
            return CaseVerdict(
                status=target_status, reason=msg, policy_summary=_POLICY_SUMMARY,
                has_contradiction=has_contra,
                needs_review=target_status in {"needs_verification", "needs_reverification", "historical_unverified"},
                current_version_verified=False, executed=executed, latest_run_id=latest_run_id,
                evidence_items=evidence_items, environment_verdicts=env_verdicts,
            )
    return CaseVerdict(
        status="not_verified", reason=f"各环境均未形成有效执行结论（{detail}）",
        policy_summary=_POLICY_SUMMARY, executed=executed, latest_run_id=latest_run_id,
        evidence_items=evidence_items, environment_verdicts=env_verdicts,
    )


def evaluate_case_verdict(
    *,
    case_version: int,
    active_links: list[LinkPolicySpec],
    evidence_items: list[NormalizedEvidence],
    environment_filter: int | None = None,
) -> CaseVerdict:
    """统一聚合用例业务裁决：先按环境隔离计算，再汇总；所有界面与覆盖率接口共用此唯一函数。"""
    del case_version
    filtered = (
        [ev for ev in evidence_items if ev.environment_id == environment_filter]
        if environment_filter is not None
        else list(evidence_items)
    )
    if not filtered:
        return CaseVerdict(status="no_evidence", reason="当前筛选条件下暂无执行证据", policy_summary=_POLICY_SUMMARY)

    by_env: dict[int | None, list[NormalizedEvidence]] = defaultdict(list)
    for ev in filtered:
        by_env[ev.environment_id].append(ev)

    sorted_keys = sorted(by_env.keys(), key=lambda k: (1, 0) if k is None else (0, k))
    env_verdicts = [
        _evaluate_env_bucket(env_id=eid, active_links=active_links, env_items=by_env[eid])
        for eid in sorted_keys
    ]
    latest_run_id = max((ev.run_id for ev in filtered), default=None)
    return _aggregate_environment_verdicts(env_verdicts, filtered, latest_run_id)
