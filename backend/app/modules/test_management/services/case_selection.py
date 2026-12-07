"""用例直接运行的选择展开与执行预览：展开执行集/目录、去重、按执行绑定划分手工/自动/专业执行器/仅证据。

预览与启动共用同一份计算结果，保证用户确认的目标、版本与环境就是实际执行的内容。
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.modules.test_management.asset_models import TestCaseExecutionLink, TestExecutionSet, TestExecutionSetMember
from app.modules.test_management.models import TestCase, TestSuite
from app.modules.test_management.schemas.execution import CaseRunPreviewOut, CaseRunSelection, CaseRunTargetOut
from app.modules.test_management.services.execution_link_service import ASSET_TYPES, resolve_assets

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


def expand_execution_set(db: Session, project_id: int, set_id: int) -> list[int]:
    """按成员顺序展开执行集：用例成员直接引用，目录成员按是否显式包含子目录展开。"""
    exec_set = db.scalar(select(TestExecutionSet).where(
        TestExecutionSet.id == set_id, TestExecutionSet.project_id == project_id
    ))
    if exec_set is None:
        raise AppError(404, "EXECUTION_SET_NOT_FOUND", "执行集不存在")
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


def load_selected_cases(db: Session, project_id: int, sel: CaseRunSelection) -> tuple[list[TestCase], list[str]]:
    """展开并去重选择范围，返回有序用例与提示信息（被删除或跨项目的 ID 不会被执行）。"""
    ordered = list(dict.fromkeys(sel.case_ids))
    if sel.execution_set_id is not None:
        ordered = list(dict.fromkeys([*ordered, *expand_execution_set(db, project_id, sel.execution_set_id)]))
    if len(ordered) > MAX_RUN_CASES:
        raise AppError(422, "RUN_SELECTION_TOO_LARGE", f"单次运行最多 {MAX_RUN_CASES} 条用例")
    rows = db.scalars(select(TestCase).where(
        TestCase.project_id == project_id, TestCase.id.in_(ordered), TestCase.deleted_at.is_(None)
    )).all() if ordered else []
    by_id = {c.id: c for c in rows}
    warnings = []
    missing = [cid for cid in ordered if cid not in by_id]
    if missing:
        warnings.append(f"{len(missing)} 条用例不存在、已删除或不属于当前项目，已忽略")
    return [by_id[cid] for cid in ordered if cid in by_id], warnings


def dedupe_key(case: TestCase, asset_type: str, asset_id: int) -> str:
    """接口目标按用例请求数据与断言区分；场景目标的输入与断言属于场景本身，按场景去重。"""
    if asset_type != "api_definition":
        return f"{asset_type}:{asset_id}"
    raw = json.dumps([case.test_data, case.assertions, case.is_idempotent], sort_keys=True, ensure_ascii=False, default=str)
    return f"{asset_type}:{asset_id}:{hashlib.sha256(raw.encode()).hexdigest()[:16]}"


def _target(case: TestCase, mode: str, **kw: object) -> CaseRunTargetOut:
    return CaseRunTargetOut(case_id=case.id, case_key=case_key(case), case_title=case.title, case_version=case.version,
                            mode=mode, **kw)  # type: ignore[arg-type]


def _targets_for_case(case: TestCase, links: list[TestCaseExecutionLink], summaries: dict, chosen: set[int]) -> list[CaseRunTargetOut]:
    usable = [lk for lk in links if summaries.get((lk.asset_type, lk.asset_id)) and summaries[(lk.asset_type, lk.asset_id)].available]
    runnable = [lk for lk in usable if ASSET_TYPES[lk.asset_type].executor in _RUNNABLE_EXECUTORS]
    picked = [lk for lk in runnable if lk.id in chosen]
    if not picked and len(runnable) == 1:
        picked = runnable
    if picked:
        out = []
        for lk in picked:
            s = summaries[(lk.asset_type, lk.asset_id)]
            out.append(_target(
                case, "auto", link_id=lk.id, binding_version=lk.version,
                coverage_role=lk.coverage_role, is_required=lk.is_required,
                asset_type=lk.asset_type, asset_id=lk.asset_id,
                asset_title=s.title, asset_revision=s.revision,
                dedupe_key=dedupe_key(case, lk.asset_type, lk.asset_id),
            ))
        return out
    if len(runnable) > 1:
        labels = [f"{ASSET_TYPES[lk.asset_type].label}：{summaries[(lk.asset_type, lk.asset_id)].title}" for lk in runnable]
        return [_target(case, "ambiguous", candidate_link_ids=[lk.id for lk in runnable], candidate_labels=labels,
                        reason="存在多个可执行绑定，请选择要运行的绑定")]
    if usable:
        lk = usable[0]
        executor = ASSET_TYPES[lk.asset_type].executor
        reason = ("该绑定由代码仓库流水线产生结果，请运行对应流水线或导入结果" if executor == "evidence"
                  else f"{ASSET_TYPES[lk.asset_type].label}需在对应专业页面执行，本次不会执行")
        s = summaries[(lk.asset_type, lk.asset_id)]
        return [_target(
            case, "evidence" if executor == "evidence" else "dedicated", link_id=lk.id,
            binding_version=lk.version, coverage_role=lk.coverage_role, is_required=lk.is_required,
            asset_type=lk.asset_type, asset_id=lk.asset_id, asset_title=s.title,
            asset_revision=s.revision, reason=reason,
        )]
    reason = "手工执行：请逐步登记实际结果" if case.case_type == "manual" else "未绑定可执行资产，按手工执行登记实际结果"
    return [_target(case, "manual", reason=reason)]


def build_preview(db: Session, project_id: int, sel: CaseRunSelection) -> CaseRunPreviewOut:
    cases, warnings = load_selected_cases(db, project_id, sel)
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
    auto = [t for t in targets if t.mode == "auto"]
    if any(t.mode == "auto" for t in targets) and sel.environment_id is None:
        warnings.append("未选择环境：自动执行将使用接口定义中的地址")
    return CaseRunPreviewOut(
        case_count=len(cases),
        manual_count=sum(1 for t in targets if t.mode == "manual"),
        auto_count=len(auto),
        unique_auto_target_count=len({t.dedupe_key for t in auto}),
        not_runnable_count=sum(1 for t in targets if t.mode in {"dedicated", "evidence"}),
        ambiguous_count=sum(1 for t in targets if t.mode == "ambiguous"),
        environment_id=sel.environment_id,
        targets=targets,
        warnings=warnings,
    )
