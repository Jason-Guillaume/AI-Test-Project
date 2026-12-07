"""用例直接运行的选择展开与执行预览：展开执行集/目录、排除归档资源、生成规范不可变执行清单。

预览与启动共用同一份规范清单与摘要算法（manifest_digest），防止确认后到排队/执行期间发生意图漂移。
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.modules.test_management.asset_models import TestCaseExecutionLink, TestExecutionSet, TestExecutionSetMember
from app.modules.test_management.models import TestCase, TestSuite
from app.modules.test_management.schemas.execution import CaseRunPreviewOut, CaseRunSelection, CaseRunTargetOut
from app.modules.test_management.services.execution_link_service import ASSET_TYPES, resolve_assets
from app.modules.test_management.services.execution_manifest import build_execution_manifest

MAX_RUN_CASES = 2000
_RUNNABLE_EXECUTORS = {"api", "scenario"}


def case_key(case: TestCase) -> str:
    """业务可读的用例编号：优先使用外部编号，否则使用平台编号。"""
    return (case.external_id or "").strip() or f"TC-{case.id}"


def suite_descendants(db: Session, project_id: int, root_ids: list[int]) -> list[int]:
    """返回目录及其全部子目录 ID（单次查询项目目录树后在内存中展开）。"""
    rows = db.execute(select(TestSuite.id, TestSuite.parent_id).where(
        TestSuite.project_id == project_id, TestSuite.deleted_at.is_(None)
    )).all()
    children: dict[int | None, list[int]] = defaultdict(list)
    for sid, parent in rows:
        children[parent].append(sid)
    out: list[int] = []
    stack = list(root_ids)
    while stack:
        sid = stack.pop()
        if sid in out:
            continue
        out.append(sid)
        stack.extend(children.get(sid, []))
    return out


def _suite_case_ids(db: Session, project_id: int, suite_ids: list[int]) -> list[int]:
    if not suite_ids:
        return []
    order = {sid: idx for idx, sid in enumerate(suite_ids)}
    rows = db.execute(select(TestCase.id, TestCase.suite_id).where(
        TestCase.project_id == project_id, TestCase.suite_id.in_(suite_ids),
        TestCase.deleted_at.is_(None), TestCase.archived_at.is_(None),
    ).order_by(TestCase.sort_order, TestCase.id)).all()
    return [cid for cid, _ in sorted(rows, key=lambda r: order.get(r[1], 0))]


def expand_execution_set(db: Session, project_id: int, set_id: int, *, allow_archived: bool = True) -> list[int]:
    """按成员顺序展开执行集：用例成员直接引用，目录成员按是否显式包含子目录展开。"""
    exec_set = db.scalar(select(TestExecutionSet).where(
        TestExecutionSet.id == set_id, TestExecutionSet.project_id == project_id
    ))
    if exec_set is None:
        raise AppError(404, "EXECUTION_SET_NOT_FOUND", "执行集不存在")
    if not allow_archived and exec_set.archived_at is not None:
        raise AppError(422, "EXECUTION_SET_ARCHIVED", "执行集已归档，禁止发起新运行")
    members = db.scalars(select(TestExecutionSetMember).where(TestExecutionSetMember.set_id == set_id)
                         .order_by(TestExecutionSetMember.sort_order, TestExecutionSetMember.id)).all()
    ids: list[int] = []
    for m in members:
        if m.case_id is not None:
            ids.append(m.case_id)
        elif m.suite_id is not None:
            suites = suite_descendants(db, project_id, [m.suite_id]) if m.include_children else [m.suite_id]
            ids.extend(_suite_case_ids(db, project_id, suites))
    return list(dict.fromkeys(ids))


def load_selected_cases(
    db: Session, project_id: int, sel: CaseRunSelection
) -> tuple[list[TestCase], list[str], int | None]:
    """展开并去重选择范围，排除已删除、已归档与跨项目用例，返回有序用例、提示与执行集版本。"""
    ordered = list(dict.fromkeys(sel.case_ids))
    set_version: int | None = None
    if sel.execution_set_id is not None:
        exec_set = db.scalar(select(TestExecutionSet).where(
            TestExecutionSet.id == sel.execution_set_id, TestExecutionSet.project_id == project_id
        ))
        if exec_set is None:
            raise AppError(404, "EXECUTION_SET_NOT_FOUND", "执行集不存在")
        if exec_set.archived_at is not None:
            raise AppError(422, "EXECUTION_SET_ARCHIVED", "执行集已归档，禁止用于新运行")
        set_version = exec_set.version
        ordered = list(dict.fromkeys([*ordered, *expand_execution_set(db, project_id, sel.execution_set_id, allow_archived=False)]))
    if len(ordered) > MAX_RUN_CASES:
        raise AppError(422, "RUN_SELECTION_TOO_LARGE", f"单次运行最多 {MAX_RUN_CASES} 条用例")
    rows = db.scalars(select(TestCase).where(
        TestCase.project_id == project_id,
        TestCase.id.in_(ordered),
        TestCase.deleted_at.is_(None),
        TestCase.archived_at.is_(None),
    )).all() if ordered else []
    by_id = {c.id: c for c in rows}
    warnings: list[str] = []
    missing = [cid for cid in ordered if cid not in by_id]
    if missing:
        warnings.append(f"{len(missing)} 条用例不存在、已归档、已删除或不属于当前项目，已排除")
    return [by_id[cid] for cid in ordered if cid in by_id], warnings, set_version


def _target(case: TestCase, mode: str, **kw: object) -> CaseRunTargetOut:
    return CaseRunTargetOut(
        case_id=case.id, case_key=case_key(case), case_title=case.title, case_version=case.version,
        mode=mode, **kw,  # type: ignore[arg-type]
    )


def _targets_for_case(case: TestCase, links: list[TestCaseExecutionLink], summaries: dict, chosen: set[int]) -> list[CaseRunTargetOut]:
    usable = [lk for lk in links if summaries.get((lk.asset_type, lk.asset_id)) and summaries[(lk.asset_type, lk.asset_id)].available]
    runnable = [lk for lk in usable if ASSET_TYPES[lk.asset_type].executor in _RUNNABLE_EXECUTORS]
    picked = [lk for lk in runnable if lk.id in chosen]
    if not picked and len(runnable) == 1:
        picked = runnable
    if picked:
        return [
            _target(
                case, "auto", link_id=lk.id, binding_version=lk.version,
                coverage_role=lk.coverage_role, is_required=lk.is_required,
                asset_type=lk.asset_type, asset_id=lk.asset_id,
                asset_title=summaries[(lk.asset_type, lk.asset_id)].title,
                asset_revision=summaries[(lk.asset_type, lk.asset_id)].revision,
            )
            for lk in picked
        ]
    if len(runnable) > 1:
        labels = [f"{ASSET_TYPES[lk.asset_type].label}：{summaries[(lk.asset_type, lk.asset_id)].title}" for lk in runnable]
        return [_target(
            case, "ambiguous", candidate_link_ids=[lk.id for lk in runnable], candidate_labels=labels,
            reason="存在多个可执行绑定，请选择要运行的绑定",
        )]
    if usable:
        lk = usable[0]
        executor = ASSET_TYPES[lk.asset_type].executor
        reason = (
            "该绑定由代码仓库流水线产生结果，请运行对应流水线或导入结果"
            if executor == "evidence"
            else f"{ASSET_TYPES[lk.asset_type].label}需在对应专业页面执行，本次不会执行"
        )
        s = summaries[(lk.asset_type, lk.asset_id)]
        return [_target(
            case, "evidence" if executor == "evidence" else "dedicated", link_id=lk.id,
            binding_version=lk.version, coverage_role=lk.coverage_role, is_required=lk.is_required,
            asset_type=lk.asset_type, asset_id=lk.asset_id, asset_title=s.title,
            asset_revision=s.revision, reason=reason,
        )]
    reason = "手工执行：请逐步登记实际结果" if case.case_type == "manual" else "未绑定可执行资产，按手工执行登记实际结果"
    return [_target(case, "manual", reason=reason)]


def build_preview_and_manifest(
    db: Session, project_id: int, sel: CaseRunSelection
) -> tuple[CaseRunPreviewOut, dict[str, Any], dict[str, Any]]:
    """同时生成执行预览与规范不可变执行清单（预览与启动共用单一算法）。"""
    cases, warnings, set_version = load_selected_cases(db, project_id, sel)
    case_ids = [c.id for c in cases]
    links = list(db.scalars(select(TestCaseExecutionLink).where(
        TestCaseExecutionLink.project_id == project_id, TestCaseExecutionLink.case_id.in_(case_ids),
        TestCaseExecutionLink.status == "active",
    ).order_by(TestCaseExecutionLink.id)).all()) if case_ids else []
    by_case: dict[int, list[TestCaseExecutionLink]] = defaultdict(list)
    for lk in links:
        by_case[lk.case_id].append(lk)
    summaries = resolve_assets(db, project_id, [(lk.asset_type, lk.asset_id) for lk in links])
    chosen = set(sel.link_ids)
    targets: list[CaseRunTargetOut] = []
    for case in cases:
        targets.extend(_targets_for_case(case, by_case.get(case.id, []), summaries, chosen))

    manifest, dedupe_groups, executable_snapshot = build_execution_manifest(
        db,
        project_id=project_id,
        cases=cases,
        targets=targets,
        environment_id=sel.environment_id,
        execution_set_id=sel.execution_set_id,
        execution_set_version=set_version,
        execution_mode=sel.execution_mode,
        max_concurrency=sel.max_concurrency,
        timeout_seconds=sel.timeout_seconds,
    )
    auto = [t for t in targets if t.mode == "auto"]
    env_snap = manifest["environment"]
    if auto and sel.environment_id is None:
        warnings.append("未选择环境：自动执行前需明确指定或确认目标环境")
    if auto and env_snap.get("is_production"):
        warnings.append(f"当前选择的是生产环境「{env_snap.get('name')}」，启动自动执行需显式确认")
    if manifest.get("missing_credentials"):
        warnings.append(
            f"引用的项目凭据缺失或无权访问（{', '.join(manifest['missing_credentials'][:5])}），启动前需补齐"
        )

    preview = CaseRunPreviewOut(
        case_count=len(cases),
        manual_count=sum(1 for t in targets if t.mode == "manual"),
        auto_count=len(auto),
        unique_auto_target_count=len(dedupe_groups),
        not_runnable_count=sum(1 for t in targets if t.mode in {"dedicated", "evidence"}),
        ambiguous_count=sum(1 for t in targets if t.mode == "ambiguous"),
        environment_id=sel.environment_id,
        environment_fingerprint=str(env_snap.get("fingerprint") or ""),
        effective_config_version=str(manifest.get("effective_config_version") or ""),
        has_sensitive_material=bool(
            env_snap.get("has_sensitive_material")
            or any(t.get("has_sensitive_material") for t in manifest.get("targets", []))
        ),
        execution_set_version=set_version,
        preview_digest=str(manifest["manifest_digest"]),
        dedupe_groups=dedupe_groups,
        targets=targets,
        warnings=warnings,
    )
    return preview, manifest, executable_snapshot


def build_preview(db: Session, project_id: int, sel: CaseRunSelection) -> CaseRunPreviewOut:
    preview, _, _ = build_preview_and_manifest(db, project_id, sel)
    return preview
