"""用例执行证据聚合与业务裁决策略引擎（C0 / C3 / C6 唯一权威口径）。

核心原则：
1. 作业生命周期（Job）与测试裁决（TestResult / TestRun）和业务用例验证状态严格解耦；
2. 按 (绑定/来源, 资产, 环境) 聚合最新最终结论（is_final=True），而非按用例全局只取最后一条；
3. 必选绑定（is_required=True）必须全部提供当前版本有效通过证据，不得被其他替代绑定掩盖；
4. 仅部分覆盖（partial）证据绝不产生完整通过（passed）；
5. 相互矛盾的有效证据保留并按失败/待复核处理，绝不静默挑取乐观结果；
6. 历史版本通过但当前用例版本或资产修订已变更时，标记为 needs_reverification（历史证据保留）；
7. 历史记录缺少覆盖角色或版本时标注 historical_unverified，绝不自动提升为 full。
"""
from __future__ import annotations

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


@dataclass(frozen=True, slots=True)
class NormalizedEvidence:
    """单条已归一化且经来源去重的最终执行证据。"""

    result_id: int
    run_id: int
    source_slot: str  # 唯一来源槽位（如 link:12 / manual / auto:asset:3 / web:4）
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
class CaseVerdict:
    """业务用例聚合裁决结果（后端单一真相源，前后端共享展示）。"""

    status: str  # passed / failed / blocked / partial_evidence / needs_verification / needs_reverification / historical_unverified / not_verified / no_evidence
    reason: str
    policy_summary: str
    has_contradiction: bool = False
    needs_review: bool = False
    current_version_verified: bool = False
    executed: bool = False
    latest_run_id: int | None = None
    evidence_items: list[NormalizedEvidence] = field(default_factory=list)


def _is_non_proving_scope(ev: NormalizedEvidence) -> bool:
    """流水线基础设施退出码或安全扫描无显式验证策略时，不得作为业务用例独立完整通过。"""
    if ev.evidence_scope == "infrastructure_pipeline":
        return True
    if ev.evidence_scope == "security_scan_check" and ev.coverage_role != "full":
        return True
    return False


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
    """校验所有必选绑定：任一失败则失败；任一缺失/过时/未执行/冲突则待验证（不可被替代绑定掩盖）。"""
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
        if ev.binding_id in checked_link_ids:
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
    """有效当前版本证据中同时存在通过与失败/错误或对账冲突时判定为矛盾。"""
    has_pass = any(ev.status == "passed" for ev in valid_items)
    has_fail = any(ev.status in FAIL_STATUSES for ev in valid_items)
    has_conflict = any(ev.reconciliation_conflict for ev in valid_items)
    return (has_pass and has_fail) or has_conflict


def _resolve_non_required_verdict(
    valid_items: list[NormalizedEvidence],
    stale_items: list[NormalizedEvidence],
    has_required_links: bool,
) -> tuple[str, str, bool]:
    """在无必选缺失/失败后，结合完整覆盖、部分覆盖、过时与历史未验证证据给出最终状态。"""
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
    if historical_only:
        return "historical_unverified", "仅有缺少覆盖角色或版本信息的历史证据，未验证通过", False
    return "not_verified", "所选目标均未执行、已跳过或已取消，尚未验证", False


_POLICY_SUMMARY = (
    "仅当前版本完整覆盖证据且全部必选绑定通过方可判定已验证通过；"
    "仅部分覆盖判为 partial_evidence；过时版本判为 needs_reverification；矛盾证据保留复核不静默乐观取优"
)


def evaluate_case_verdict(
    *,
    case_version: int,
    active_links: list[LinkPolicySpec],
    evidence_items: list[NormalizedEvidence],
) -> CaseVerdict:
    """统一聚合用例业务裁决：所有界面与覆盖率接口共用此唯一裁决函数。"""
    if not evidence_items:
        return CaseVerdict(status="no_evidence", reason="当前筛选条件下暂无执行证据", policy_summary=_POLICY_SUMMARY)

    latest_run_id = max((ev.run_id for ev in evidence_items), default=None)
    executed_items = [ev for ev in evidence_items if ev.status not in NON_EVIDENCE_STATUSES]
    if not executed_items:
        return CaseVerdict(
            status="not_verified", reason="所有目标均为未执行、已取消或已跳过，未通过验证",
            policy_summary=_POLICY_SUMMARY, executed=False, latest_run_id=latest_run_id, evidence_items=evidence_items,
        )

    valid_current = [ev for ev in executed_items if not ev.is_stale]
    stale_items = [ev for ev in executed_items if ev.is_stale]
    required_links = [lk for lk in active_links if lk.is_required]
    by_link = {ev.binding_id: ev for ev in evidence_items if ev.binding_id is not None}
    required_direct = [ev for ev in evidence_items if ev.is_required]

    if required_links or required_direct:
        req_status, req_reason, req_contradiction = _evaluate_required_slots(required_links, by_link, required_direct)
        if req_status is not None:
            return CaseVerdict(
                status=req_status, reason=req_reason, policy_summary=_POLICY_SUMMARY,
                has_contradiction=req_contradiction, needs_review=req_contradiction or req_status == "needs_verification",
                current_version_verified=False, executed=True, latest_run_id=latest_run_id, evidence_items=evidence_items,
            )

    if _detect_contradiction(valid_current):
        has_conflict = any(ev.reconciliation_conflict for ev in valid_current)
        reason = (
            "存在结果对账冲突（如 JUnit 与 Allure 结论不一致），禁止判定完整通过，请复核"
            if has_conflict
            else "存在相互矛盾的有效执行证据（部分通过、部分失败），已按失败保留全部结果待复核"
        )
        return CaseVerdict(
            status="failed", reason=reason, policy_summary=_POLICY_SUMMARY,
            has_contradiction=True, needs_review=True, current_version_verified=False,
            executed=True, latest_run_id=latest_run_id, evidence_items=evidence_items,
        )

    status, reason, verified = _resolve_non_required_verdict(valid_current, stale_items, bool(required_links or required_direct))
    return CaseVerdict(
        status=status, reason=reason, policy_summary=_POLICY_SUMMARY,
        needs_review=status in {"needs_verification", "needs_reverification", "historical_unverified"},
        current_version_verified=verified, executed=True, latest_run_id=latest_run_id, evidence_items=evidence_items,
    )
