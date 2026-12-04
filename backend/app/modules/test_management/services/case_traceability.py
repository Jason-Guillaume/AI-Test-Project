"""用例追溯一致性与旧执行字段同步：需求 → 测试点 → 用例均为可选关联，但不得自相矛盾。"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.modules.test_management.asset_models import TestCaseExecutionLink
from app.modules.test_management.models import TestCase, TestPoint


def reconcile_requirement_point(db: Session, case: TestCase) -> None:
    """用例关联测试点时：测试点属于需求 A 而用例声明需求 B 则拒绝；用例未声明需求则继承测试点的需求。"""
    if case.test_point_id is None:
        return
    point_req = db.scalar(select(TestPoint.requirement_id).where(TestPoint.id == case.test_point_id))
    if point_req is None:
        return
    if case.requirement_id is None:
        case.requirement_id = point_req
    elif case.requirement_id != point_req:
        raise AppError(422, "TRACE_LINK_CONFLICT", "所选测试点属于其他需求，请调整需求或测试点关联")


def sync_legacy_execution_links(db: Session, case: TestCase, user_id: int | None) -> None:
    """用例旧字段 api_definition_id / scenario_id 仍可编辑：保证存在对应的类型化执行绑定，不删除用户已有绑定。"""
    wanted = [("api_definition", case.api_definition_id), ("scenario", case.scenario_id)]
    for asset_type, asset_id in wanted:
        if asset_id is None:
            continue
        exists = db.scalar(select(TestCaseExecutionLink.id).where(
            TestCaseExecutionLink.case_id == case.id, TestCaseExecutionLink.asset_type == asset_type,
            TestCaseExecutionLink.asset_id == asset_id,
        ))
        if exists is None:
            db.add(TestCaseExecutionLink(project_id=case.project_id, case_id=case.id, asset_type=asset_type, asset_id=asset_id,
                                         provenance="migrated", note="由用例编辑器的执行字段同步", created_by=user_id))
