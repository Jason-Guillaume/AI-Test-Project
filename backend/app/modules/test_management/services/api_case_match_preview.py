"""测试用例与接口定义自动匹配预览（含证据层级、竞争候选与防漂移摘要）及安全确认服务。"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.system.service import record_audit
from app.modules.test_management.asset_models import TestCaseExecutionLink
from app.modules.test_management.models import TestCase, TestCaseRevision
from app.modules.test_management.schemas.api_matching import (
    ApiCandidateOut,
    ApiLinkSummaryOut,
    AutoBindApisOut,
    AutoBindApisPreviewOut,
    AutoBindApisRequest,
    AutoBindCandidateOut,
    AutoBindFailureItem,
)
from app.modules.test_management.services.api_case_matcher import (
    ApiDefinitionMatcher,
    ApiRef,
    CaseMatchResult,
)
from app.modules.test_management.services.case_revision_service import validate_case_refs
from app.modules.test_management.services.common import build_case_snapshot
from app.modules.test_management.services.export_service import resolve_descendant_suite_ids


def case_display_key(case: TestCase) -> str:
    """返回用例稳定业务编号（优先外部编号，缺失时回退 CASE-<id>）。"""
    ext = (case.external_id or "").strip()
    return ext if ext else f"CASE-{case.id}"


def bump_case_version(db: Session, case: TestCase, user_id: int, note: str) -> None:
    """递增用例版本号并写入一条版本快照。"""
    case.version += 1
    db.add(
        TestCaseRevision(
            case_id=case.id,
            version=case.version,
            snapshot=build_case_snapshot(case),
            changed_by=user_id,
            change_note=note,
        )
    )


def _load_target_cases(db: Session, project_id: int, body: AutoBindApisRequest) -> list[TestCase]:
    stmt = select(TestCase).where(
        TestCase.project_id == project_id,
        TestCase.deleted_at.is_(None),
        TestCase.archived_at.is_(None),
    )
    if body.case_ids:
        stmt = stmt.where(TestCase.id.in_(body.case_ids))
    elif body.suite_id is not None:
        suite_ids = (
            resolve_descendant_suite_ids(db, project_id, body.suite_id)
            if body.include_descendants
            else [body.suite_id]
        )
        stmt = stmt.where(TestCase.suite_id.in_(suite_ids))
    return list(db.scalars(stmt.order_by(TestCase.id.asc())).all())


def _load_case_api_links(
    db: Session, project_id: int, case_ids: list[int]
) -> dict[tuple[int, int], TestCaseExecutionLink]:
    if not case_ids:
        return {}
    links = db.scalars(
        select(TestCaseExecutionLink).where(
            TestCaseExecutionLink.project_id == project_id,
            TestCaseExecutionLink.case_id.in_(case_ids),
            TestCaseExecutionLink.asset_type == "api_definition",
        )
    ).all()
    return {(lk.case_id, lk.asset_id): lk for lk in links}


def _collect_link_summaries(
    case: TestCase, links_for_case: list[TestCaseExecutionLink], matcher: ApiDefinitionMatcher
) -> tuple[str, list[ApiLinkSummaryOut]]:
    primary_ref = matcher.get_ref(case.api_definition_id) if case.api_definition_id else None
    primary_label = primary_ref.label if primary_ref else ""
    secondary: list[ApiLinkSummaryOut] = []
    for lk in sorted(links_for_case, key=lambda item: item.id):
        if lk.status != "active":
            continue
        ref = matcher.get_ref(lk.asset_id)
        if ref is None or case.api_definition_id == ref.id:
            continue
        secondary.append(
            ApiLinkSummaryOut(
                link_id=lk.id, api_definition_id=ref.id, method=ref.method,
                path=ref.path, name=ref.name, provenance=lk.provenance, is_primary=False,
            )
        )
    return primary_label, secondary


def _decide_action(
    case: TestCase, match: CaseMatchResult, overwrite_existing: bool
) -> tuple[str, bool, str]:
    if case.api_definition_id is not None and not overwrite_existing:
        return "skip_already_bound", False, "用例已绑定主接口，默认保留既有绑定（需显式开启覆盖）"
    if match.is_ambiguous:
        return "review_ambiguous", False, "存在多个竞争接口候选，请人工确认目标接口"
    if match.api_ref is None:
        return "unmatched", False, "未匹配到项目内接口定义"
    if case.api_definition_id == match.api_ref.id:
        return "skip_already_bound", False, "用例已绑定该接口，无需重复变更"
    if match.evidence_tier == "precondition":
        return "review_precondition_only", True, "仅在前置条件命中接口（可能为登录/准备步骤），需人工勾选确认"
    if case.api_definition_id is not None:
        return "rebind", True, f"覆盖改绑主接口为 {match.api_ref.method} {match.api_ref.path}"
    return "bind", True, f"按 {match.evidence_tier}/{match.match_tier} 建议绑定 {match.api_ref.method} {match.api_ref.path}"


def _build_candidate(
    case: TestCase,
    links_for_case: list[TestCaseExecutionLink],
    matcher: ApiDefinitionMatcher,
    body: AutoBindApisRequest,
) -> AutoBindCandidateOut:
    primary_label, secondary = _collect_link_summaries(case, links_for_case, matcher)
    match = matcher.match_case_detailed(
        title=case.title, preconditions=case.preconditions, steps=case.steps or []
    )
    action, selectable, reason = _decide_action(case, match, body.overwrite_existing)
    competing = [
        ApiCandidateOut(
            api_definition_id=c.id, method=c.method, path=c.path, name=c.name, label=c.label
        )
        for c in match.competing_candidates
    ]
    return AutoBindCandidateOut(
        case_id=case.id,
        case_key=case_display_key(case),
        case_title=case.title,
        case_version=case.version,
        current_primary_api_id=case.api_definition_id,
        current_primary_api_label=primary_label,
        current_secondary_links=secondary,
        matched_api_definition_id=match.api_ref.id if match.api_ref else None,
        matched_method=match.matched_method,
        matched_path=match.matched_path,
        matched_api_label=match.api_ref.label if match.api_ref else "",
        evidence_tier=match.evidence_tier,  # type: ignore[arg-type]
        match_tier=match.match_tier,  # type: ignore[arg-type]
        competing_candidates=competing,
        is_ambiguous=match.is_ambiguous,
        proposed_action=action,  # type: ignore[arg-type]
        selectable=selectable,
        reason=reason,
    )


def _compute_preview_digest(
    project_id: int,
    body: AutoBindApisRequest,
    matcher: ApiDefinitionMatcher,
    cases: list[TestCase],
    candidates: list[AutoBindCandidateOut],
) -> str:
    payload: dict[str, Any] = {
        "project_id": project_id,
        "options": {
            "api_definition_id": body.api_definition_id,
            "suite_id": body.suite_id,
            "include_descendants": body.include_descendants,
            "case_ids": sorted(set(body.case_ids)) if body.case_ids else None,
            "set_case_type_api": body.set_case_type_api,
            "overwrite_existing": body.overwrite_existing,
            "normalize_route_fallback": body.normalize_route_fallback,
        },
        "apis": [[r.id, r.method, r.path, r.version] for r in matcher.refs],
        "cases": [[c.id, c.version, c.api_definition_id, c.case_type] for c in cases],
        "candidates": [
            [
                item.case_id,
                item.current_primary_api_id,
                [lk.api_definition_id for lk in item.current_secondary_links],
                item.matched_api_definition_id,
                item.is_ambiguous,
                item.proposed_action,
            ]
            for item in candidates
        ],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _evaluate_preview_state(
    db: Session, project_id: int, body: AutoBindApisRequest
) -> tuple[list[TestCase], ApiDefinitionMatcher, dict[tuple[int, int], TestCaseExecutionLink], AutoBindApisPreviewOut]:
    if body.api_definition_id is not None:
        validate_case_refs(db, project_id, api_definition_id=body.api_definition_id)
    cases = _load_target_cases(db, project_id, body)
    matcher = ApiDefinitionMatcher.from_db(
        db,
        project_id,
        api_definition_id=body.api_definition_id,
        allow_normalized_fallback=body.normalize_route_fallback,
    )
    existing_links = _load_case_api_links(db, project_id, [c.id for c in cases])
    links_by_case: dict[int, list[TestCaseExecutionLink]] = {}
    for (cid, _), lk in existing_links.items():
        links_by_case.setdefault(cid, []).append(lk)

    candidates = [_build_candidate(c, links_by_case.get(c.id, []), matcher, body) for c in cases]
    digest = _compute_preview_digest(project_id, body, matcher, cases, candidates)
    preview = AutoBindApisPreviewOut(
        scanned=len(cases),
        matched=sum(1 for it in candidates if it.proposed_action in {"bind", "rebind"}),
        already_bound=sum(1 for it in candidates if it.proposed_action == "skip_already_bound"),
        unmatched=sum(1 for it in candidates if it.proposed_action == "unmatched"),
        ambiguous=sum(1 for it in candidates if it.proposed_action == "review_ambiguous"),
        precondition_only=sum(1 for it in candidates if it.proposed_action == "review_precondition_only"),
        preview_digest=digest,
        candidates=candidates,
    )
    return cases, matcher, existing_links, preview


def preview_auto_bind_api_cases(
    db: Session, auth: AuthContext, project_id: int, body: AutoBindApisRequest
) -> AutoBindApisPreviewOut:
    """预览接口用例自动匹配结果，返回证据层级、竞争候选与确定性防漂移摘要（不落库）。"""
    require_project_role(db, auth, project_id, min_role="tester")
    _, _, _, preview = _evaluate_preview_state(db, project_id, body)
    return preview


def bind_case_to_api(
    db: Session,
    case: TestCase,
    ref: ApiRef,
    *,
    set_case_type_api: bool,
    existing_links: dict[tuple[int, int], TestCaseExecutionLink],
    user_id: int,
    provenance: str = "auto_matched",
    note: str = "",
) -> bool:
    """幂等将用例主接口与执行绑定关联到目标接口，返回是否发生实际状态变更。"""
    case_changed = False
    if case.api_definition_id != ref.id:
        case.api_definition_id = ref.id
        case_changed = True
    if set_case_type_api and case.case_type != "api":
        case.case_type = "api"
        case_changed = True
    if case_changed:
        bump_case_version(db, case, user_id, note or f"自动绑定接口：{ref.method} {ref.path}")

    link_changed = False
    existing = existing_links.get((case.id, ref.id))
    if existing is None:
        link = TestCaseExecutionLink(
            project_id=case.project_id,
            case_id=case.id,
            asset_type="api_definition",
            asset_id=ref.id,
            provenance=provenance,
            note=note or f"按接口路径自动绑定：{ref.method} {ref.path}",
            created_by=user_id,
        )
        db.add(link)
        existing_links[(case.id, ref.id)] = link
        link_changed = True
    elif existing.status != "active":
        existing.status = "active"
        link_changed = True
    return case_changed or link_changed


def _resolve_confirm_selections(
    body: AutoBindApisRequest,
    cases_by_id: dict[int, TestCase],
    candidates_by_id: dict[int, AutoBindCandidateOut],
    matcher: ApiDefinitionMatcher,
) -> tuple[list[tuple[TestCase, ApiRef]], list[AutoBindFailureItem], int, int]:
    """解析确认阶段要落库的 (case, api_ref) 清单，并汇总过期/未解析项。"""
    plans: list[tuple[TestCase, ApiRef]] = []
    failures: list[AutoBindFailureItem] = []
    stale = unresolved = 0

    if body.selected_bindings is not None:
        for item in body.selected_bindings:
            case = cases_by_id.get(item.case_id)
            if case is None:
                stale += 1
                failures.append(AutoBindFailureItem(case_id=item.case_id, api_definition_id=item.api_definition_id, code="STALE_CASE", reason="用例已删除、归档或不在当前预览范围内"))
                continue
            ref = matcher.get_ref(item.api_definition_id)
            if ref is None:
                unresolved += 1
                failures.append(AutoBindFailureItem(case_id=item.case_id, api_definition_id=item.api_definition_id, code="UNRESOLVED_API", reason="目标接口不存在或已删除"))
                continue
            if case.api_definition_id is not None and case.api_definition_id != ref.id and not body.overwrite_existing:
                failures.append(AutoBindFailureItem(case_id=item.case_id, api_definition_id=item.api_definition_id, code="EXISTING_BINDING_PROTECTED", reason="用例已有主接口绑定，需显式开启 overwrite_existing 才可覆盖"))
                continue
            plans.append((case, ref))
        return plans, failures, stale, unresolved

    selected_set = set(body.selected_case_ids) if body.selected_case_ids is not None else None
    if selected_set is not None:
        for cid in sorted(selected_set):
            if cid not in cases_by_id:
                stale += 1
                failures.append(AutoBindFailureItem(case_id=cid, code="STALE_CASE", reason="所选用例已删除、归档或不在当前预览范围内"))
    for cid, cand in candidates_by_id.items():
        if selected_set is not None and cid not in selected_set:
            continue
        allowed = {"bind", "rebind", "review_precondition_only"} if selected_set is not None else {"bind", "rebind"}
        if cand.proposed_action not in allowed or cand.matched_api_definition_id is None:
            if selected_set is not None:
                failures.append(AutoBindFailureItem(case_id=cid, code="NOT_ACTIONABLE", reason=cand.reason))
            continue
        ref = matcher.get_ref(cand.matched_api_definition_id)
        if ref is None:
            unresolved += 1
            failures.append(AutoBindFailureItem(case_id=cid, api_definition_id=cand.matched_api_definition_id, code="UNRESOLVED_API", reason="匹配接口已失效"))
            continue
        plans.append((cases_by_id[cid], ref))
    return plans, failures, stale, unresolved


def confirm_auto_bind_api_cases(
    db: Session, auth: AuthContext, project_id: int, body: AutoBindApisRequest
) -> AutoBindApisOut:
    """校验防漂移摘要并在单事务内幂等应用已选接口绑定变更。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    cases, matcher, existing_links, preview = _evaluate_preview_state(db, project_id, body)
    if body.preview_digest and body.preview_digest != preview.preview_digest:
        raise AppError(
            409,
            "PREVIEW_DIGEST_MISMATCH",
            "自动绑定预览快照已过期（用例、接口目录或参数已变更），请重新预览后再确认",
        )
    if not cases and not body.selected_bindings and not body.selected_case_ids:
        return AutoBindApisOut(preview_digest=preview.preview_digest)

    cases_by_id = {c.id: c for c in cases}
    candidates_by_id = {cand.case_id: cand for cand in preview.candidates}
    plans, failures, stale, unresolved = _resolve_confirm_selections(body, cases_by_id, candidates_by_id, matcher)

    updated = 0
    explicit_selection = body.selected_bindings is not None or body.selected_case_ids is not None
    if not explicit_selection and body.set_case_type_api:
        for case in cases:
            if case.api_definition_id is not None and not body.overwrite_existing:
                same_scope = body.api_definition_id is None or case.api_definition_id == body.api_definition_id
                if same_scope and case.case_type != "api":
                    case.case_type = "api"
                    bump_case_version(db, case, auth.user_id, "批量归类为接口用例")
                    updated += 1

    for case, ref in plans:
        if bind_case_to_api(
            db, case, ref, set_case_type_api=body.set_case_type_api,
            existing_links=existing_links, user_id=auth.user_id,
        ):
            updated += 1

    if updated > 0:
        record_audit(
            db, action="test_case.auto_bind_apis", resource_type="test_case", resource_id=project_id,
            summary=f"批量自动绑定接口用例：扫描 {len(cases)}，命中 {len(plans)}，更新 {updated}，歧义 {preview.ambiguous}",
            actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
        )
        db.commit()

    return AutoBindApisOut(
        scanned=preview.scanned, matched=len(plans), updated=updated,
        already_bound=preview.already_bound, unmatched=preview.unmatched, ambiguous=preview.ambiguous,
        stale=stale, unresolved=unresolved, failed=len(failures),
        preview_digest=preview.preview_digest, failures=failures,
    )
