"""测试用例与接口定义之间的双向关联查看、解绑与改绑服务。"""
from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.api_testing.models import ApiDefinition
from app.modules.system.service import record_audit
from app.modules.test_management.asset_models import TestCaseExecutionLink
from app.modules.test_management.models import TestCase
from app.modules.test_management.schemas.api_matching import (
    ApiCasesLinkMutationOut,
    ApiCasesRebindRequest,
    ApiCasesUnbindRequest,
    ApiLinkSummaryOut,
    CaseApiRebindRequest,
    LinkedCaseItemOut,
    TestCaseApiLinksOut,
)
from app.modules.test_management.services.api_case_match_preview import (
    bind_case_to_api,
    bump_case_version,
    case_display_key,
)
from app.modules.test_management.services.api_case_matcher import ApiRef


def _load_active_case(db: Session, project_id: int, case_id: int) -> TestCase:
    case = db.scalar(
        select(TestCase).where(TestCase.id == case_id, TestCase.project_id == project_id, TestCase.deleted_at.is_(None))
    )
    if case is None:
        raise AppError(404, "TEST_CASE_NOT_FOUND", "测试用例不存在")
    return case


def _load_active_api(db: Session, project_id: int, api_definition_id: int) -> ApiRef:
    row = db.execute(
        select(ApiDefinition.id, ApiDefinition.method, ApiDefinition.path, ApiDefinition.name, ApiDefinition.version).where(
            ApiDefinition.id == api_definition_id,
            ApiDefinition.project_id == project_id,
            ApiDefinition.deleted_at.is_(None),
        )
    ).first()
    if row is None:
        raise AppError(404, "API_DEFINITION_NOT_FOUND", "接口定义不存在或不属于当前项目")
    return ApiRef(id=row[0], method=row[1], path=row[2], name=row[3], version=int(row[4] or 1))


def _fallback_primary_api_id(db: Session, project_id: int, case_id: int) -> int | None:
    return db.scalar(
        select(TestCaseExecutionLink.asset_id)
        .where(
            TestCaseExecutionLink.project_id == project_id,
            TestCaseExecutionLink.case_id == case_id,
            TestCaseExecutionLink.asset_type == "api_definition",
            TestCaseExecutionLink.status == "active",
        )
        .order_by(TestCaseExecutionLink.id.asc())
    )


def _unlink_case_from_api(
    db: Session, *, project_id: int, case: TestCase, api_definition_id: int, user_id: int, note: str
) -> bool:
    links = list(
        db.scalars(
            select(TestCaseExecutionLink).where(
                TestCaseExecutionLink.project_id == project_id,
                TestCaseExecutionLink.case_id == case.id,
                TestCaseExecutionLink.asset_type == "api_definition",
                TestCaseExecutionLink.asset_id == api_definition_id,
            )
        ).all()
    )
    changed = False
    for lk in links:
        db.delete(lk)
        changed = True
    if links:
        db.flush()
    if case.api_definition_id == api_definition_id:
        case.api_definition_id = _fallback_primary_api_id(db, project_id, case.id)
        bump_case_version(db, case, user_id, note)
        changed = True
    return changed


def _ensure_secondary_link(
    db: Session,
    *,
    project_id: int,
    case: TestCase,
    ref: ApiRef,
    existing_links: dict[tuple[int, int], TestCaseExecutionLink],
    user_id: int,
    note: str,
) -> bool:
    existing = existing_links.get((case.id, ref.id))
    if existing is None:
        link = TestCaseExecutionLink(
            project_id=project_id, case_id=case.id, asset_type="api_definition",
            asset_id=ref.id, provenance="manual", note=note, created_by=user_id,
        )
        db.add(link)
        existing_links[(case.id, ref.id)] = link
        return True
    if existing.status != "active":
        existing.status = "active"
        return True
    return False


def _apply_single_rebind(
    db: Session,
    *,
    project_id: int,
    case: TestCase,
    src_ref: ApiRef,
    dst_ref: ApiRef,
    body: ApiCasesRebindRequest,
    existing_links: dict[tuple[int, int], TestCaseExecutionLink],
    user_id: int,
    note: str,
) -> bool:
    changed = (
        bind_case_to_api(
            db, case, dst_ref, set_case_type_api=False,
            existing_links=existing_links, user_id=user_id, provenance="manual", note=note,
        )
        if body.set_as_primary
        else _ensure_secondary_link(
            db, project_id=project_id, case=case, ref=dst_ref,
            existing_links=existing_links, user_id=user_id, note=note,
        )
    )
    if body.remove_source_link:
        src_link = existing_links.pop((case.id, src_ref.id), None)
        if src_link is not None:
            db.delete(src_link)
            changed = True
        if case.api_definition_id == src_ref.id:
            case.api_definition_id = dst_ref.id
            bump_case_version(db, case, user_id, note)
            changed = True
    return changed


def list_case_api_links(db: Session, auth: AuthContext, project_id: int, case_id: int) -> TestCaseApiLinksOut:
    """用例侧：查询用例的主绑定接口与全部活跃接口执行绑定。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    case = _load_active_case(db, project_id, case_id)
    links = list(
        db.scalars(
            select(TestCaseExecutionLink)
            .where(
                TestCaseExecutionLink.project_id == project_id,
                TestCaseExecutionLink.case_id == case_id,
                TestCaseExecutionLink.asset_type == "api_definition",
                TestCaseExecutionLink.status == "active",
            )
            .order_by(TestCaseExecutionLink.id.asc())
        ).all()
    )
    api_ids = {lk.asset_id for lk in links} | ({case.api_definition_id} if case.api_definition_id is not None else set())
    apis_by_id: dict[int, ApiRef] = {}
    if api_ids:
        rows = db.execute(
            select(ApiDefinition.id, ApiDefinition.method, ApiDefinition.path, ApiDefinition.name).where(
                ApiDefinition.project_id == project_id, ApiDefinition.id.in_(api_ids), ApiDefinition.deleted_at.is_(None)
            )
        ).all()
        apis_by_id = {r[0]: ApiRef(id=r[0], method=r[1], path=r[2], name=r[3]) for r in rows}

    items: list[ApiLinkSummaryOut] = []
    seen_ids: set[int] = set()
    for lk in links:
        ref = apis_by_id.get(lk.asset_id)
        if ref is None:
            continue
        seen_ids.add(ref.id)
        items.append(
            ApiLinkSummaryOut(
                link_id=lk.id, api_definition_id=ref.id, method=ref.method, path=ref.path,
                name=ref.name, provenance=lk.provenance, is_primary=(case.api_definition_id == ref.id),
            )
        )
    if case.api_definition_id is not None and case.api_definition_id not in seen_ids and case.api_definition_id in apis_by_id:
        ref = apis_by_id[case.api_definition_id]
        items.insert(
            0,
            ApiLinkSummaryOut(
                link_id=None, api_definition_id=ref.id, method=ref.method, path=ref.path,
                name=ref.name, provenance="manual", is_primary=True,
            ),
        )
    return TestCaseApiLinksOut(case_id=case.id, primary_api_definition_id=case.api_definition_id, links=items)


def rebind_case_api_link(
    db: Session, auth: AuthContext, project_id: int, case_id: int, body: CaseApiRebindRequest
) -> TestCaseApiLinksOut:
    """用例侧：将用例绑定或改绑到指定接口（可选清理旧主接口绑定）。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    case = _load_active_case(db, project_id, case_id)
    target_ref = _load_active_api(db, project_id, body.api_definition_id)
    prev_primary = case.api_definition_id
    existing_links = {
        (lk.case_id, lk.asset_id): lk
        for lk in db.scalars(
            select(TestCaseExecutionLink).where(
                TestCaseExecutionLink.project_id == project_id,
                TestCaseExecutionLink.case_id == case.id,
                TestCaseExecutionLink.asset_type == "api_definition",
            )
        ).all()
    }
    if body.make_primary:
        bind_case_to_api(
            db, case, target_ref, set_case_type_api=body.set_case_type_api,
            existing_links=existing_links, user_id=auth.user_id,
            provenance="manual", note=body.note or f"改绑接口：{target_ref.method} {target_ref.path}",
        )
        if body.remove_previous_primary_link and prev_primary is not None and prev_primary != target_ref.id:
            prev_link = existing_links.get((case.id, prev_primary))
            if prev_link is not None:
                db.delete(prev_link)
    else:
        _ensure_secondary_link(
            db, project_id=project_id, case=case, ref=target_ref, existing_links=existing_links,
            user_id=auth.user_id, note=body.note or f"添加辅助关联接口：{target_ref.method} {target_ref.path}",
        )
    record_audit(
        db, action="test_case.rebind_api", resource_type="test_case", resource_id=case.id,
        summary=f"用例 #{case.id} 绑定/改绑接口：{target_ref.method} {target_ref.path}",
        actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
    )
    db.commit()
    return list_case_api_links(db, auth, project_id, case_id)


def unbind_case_api_link(
    db: Session, auth: AuthContext, project_id: int, case_id: int, api_definition_id: int
) -> TestCaseApiLinksOut:
    """用例侧：解除用例与指定接口的关联，若为主绑定则自动降级到其余活跃接口或清空。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    case = _load_active_case(db, project_id, case_id)
    if _unlink_case_from_api(
        db, project_id=project_id, case=case, api_definition_id=api_definition_id,
        user_id=auth.user_id, note=f"解除关联接口 #{api_definition_id}",
    ):
        record_audit(
            db, action="test_case.unbind_api", resource_type="test_case", resource_id=case.id,
            summary=f"用例 #{case.id} 解除关联接口 #{api_definition_id}",
            actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
        )
        db.commit()
    return list_case_api_links(db, auth, project_id, case_id)


def list_api_linked_cases(
    db: Session, auth: AuthContext, project_id: int, api_definition_id: int
) -> list[LinkedCaseItemOut]:
    """接口侧：列出直接主绑定或通过执行绑定关联到该接口的全部活跃用例。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    _load_active_api(db, project_id, api_definition_id)
    links = list(
        db.scalars(
            select(TestCaseExecutionLink).where(
                TestCaseExecutionLink.project_id == project_id,
                TestCaseExecutionLink.asset_type == "api_definition",
                TestCaseExecutionLink.asset_id == api_definition_id,
                TestCaseExecutionLink.status == "active",
            )
        ).all()
    )
    link_by_case = {lk.case_id: lk for lk in links}
    cond = TestCase.api_definition_id == api_definition_id
    if link_by_case:
        cond = or_(cond, TestCase.id.in_(list(link_by_case.keys())))
    cases = list(
        db.scalars(
            select(TestCase)
            .where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None), cond)
            .order_by(TestCase.id.asc())
        ).all()
    )
    return [
        LinkedCaseItemOut(
            case_id=c.id, case_key=case_display_key(c), title=c.title, case_type=c.case_type,
            priority=c.priority, review_status=c.review_status,
            is_primary=(c.api_definition_id == api_definition_id),
            link_id=link_by_case[c.id].id if c.id in link_by_case else None,
            provenance=link_by_case[c.id].provenance if c.id in link_by_case else "manual",
        )
        for c in cases
    ]


def batch_unbind_api_cases(
    db: Session, auth: AuthContext, project_id: int, api_definition_id: int, body: ApiCasesUnbindRequest
) -> ApiCasesLinkMutationOut:
    """接口侧：批量解除指定用例与当前接口的关联。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    api_ref = _load_active_api(db, project_id, api_definition_id)
    unique_ids = list(dict.fromkeys(body.case_ids))
    cases = {
        c.id: c
        for c in db.scalars(
            select(TestCase).where(TestCase.project_id == project_id, TestCase.id.in_(unique_ids), TestCase.deleted_at.is_(None))
        ).all()
    }
    updated = skipped = stale = 0
    affected: list[int] = []
    for cid in unique_ids:
        case = cases.get(cid)
        if case is None:
            stale += 1
            continue
        if _unlink_case_from_api(
            db, project_id=project_id, case=case, api_definition_id=api_definition_id,
            user_id=auth.user_id, note=f"从接口 {api_ref.method} {api_ref.path} 解除绑定",
        ):
            updated += 1
            affected.append(cid)
        else:
            skipped += 1
    if updated > 0:
        record_audit(
            db, action="api_definition.unbind_cases", resource_type="api_definition", resource_id=api_definition_id,
            summary=f"接口 {api_ref.method} {api_ref.path} 批量解绑用例 {updated} 条",
            actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
        )
        db.commit()
    return ApiCasesLinkMutationOut(updated=updated, skipped=skipped, stale=stale, affected_case_ids=affected)


def batch_rebind_api_cases(
    db: Session, auth: AuthContext, project_id: int, api_definition_id: int, body: ApiCasesRebindRequest
) -> ApiCasesLinkMutationOut:
    """接口侧：单事务内将已选关联用例从原接口改绑到目标接口。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    src_ref = _load_active_api(db, project_id, api_definition_id)
    dst_ref = _load_active_api(db, project_id, body.target_api_definition_id)
    if src_ref.id == dst_ref.id:
        raise AppError(400, "REBIND_SAME_API", "目标接口与原接口相同，无需改绑")

    unique_ids = list(dict.fromkeys(body.case_ids))
    cases = {
        c.id: c
        for c in db.scalars(
            select(TestCase).where(TestCase.project_id == project_id, TestCase.id.in_(unique_ids), TestCase.deleted_at.is_(None))
        ).all()
    }
    existing_links = {
        (lk.case_id, lk.asset_id): lk
        for lk in db.scalars(
            select(TestCaseExecutionLink).where(
                TestCaseExecutionLink.project_id == project_id,
                TestCaseExecutionLink.case_id.in_(list(cases.keys()) or [-1]),
                TestCaseExecutionLink.asset_type == "api_definition",
            )
        ).all()
    }
    updated = skipped = stale = 0
    affected: list[int] = []
    note = body.note or f"接口改绑：{src_ref.method} {src_ref.path} -> {dst_ref.method} {dst_ref.path}"
    for cid in unique_ids:
        case = cases.get(cid)
        if case is None:
            stale += 1
            continue
        src_link = existing_links.get((case.id, src_ref.id))
        if case.api_definition_id != src_ref.id and not (src_link is not None and src_link.status == "active"):
            skipped += 1
            continue
        if _apply_single_rebind(
            db, project_id=project_id, case=case, src_ref=src_ref, dst_ref=dst_ref,
            body=body, existing_links=existing_links, user_id=auth.user_id, note=note,
        ):
            updated += 1
            affected.append(cid)
        else:
            skipped += 1

    if updated > 0:
        record_audit(
            db, action="api_definition.rebind_cases", resource_type="api_definition", resource_id=dst_ref.id,
            summary=f"接口 {src_ref.method} {src_ref.path} 批量改绑 {updated} 条用例至 {dst_ref.method} {dst_ref.path}",
            actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
        )
        db.commit()
    return ApiCasesLinkMutationOut(updated=updated, skipped=skipped, stale=stale, affected_case_ids=affected)
