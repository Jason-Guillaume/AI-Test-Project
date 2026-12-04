"""执行集服务：用例库内可复用的选择清单（引用用例或目录，不复制用例），支持乐观锁、归档与恢复。"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.test_management.asset_models import TestExecutionSet, TestExecutionSetMember
from app.modules.test_management.models import TestCase, TestSuite
from app.modules.test_management.schemas.execution import (
    ExecutionSetCreate,
    ExecutionSetDetailOut,
    ExecutionSetMemberIn,
    ExecutionSetMemberOut,
    ExecutionSetOut,
    ExecutionSetUpdate,
)
from app.modules.test_management.services.case_selection import case_key, expand_execution_set


def _load(db: Session, project_id: int, set_id: int) -> TestExecutionSet:
    row = db.scalar(select(TestExecutionSet).where(TestExecutionSet.id == set_id, TestExecutionSet.project_id == project_id))
    if row is None:
        raise AppError(404, "EXECUTION_SET_NOT_FOUND", "执行集不存在")
    return row


def _validate_members(db: Session, project_id: int, members: list[ExecutionSetMemberIn]) -> None:
    case_ids = {m.case_id for m in members if m.case_id}
    suite_ids = {m.suite_id for m in members if m.suite_id}
    if case_ids:
        found = set(db.scalars(select(TestCase.id).where(
            TestCase.project_id == project_id, TestCase.id.in_(case_ids), TestCase.deleted_at.is_(None))).all())
        if found != case_ids:
            raise AppError(422, "EXECUTION_SET_MEMBER_INVALID", f"用例不存在或不属于当前项目：{sorted(case_ids - found)}")
    if suite_ids:
        found = set(db.scalars(select(TestSuite.id).where(
            TestSuite.project_id == project_id, TestSuite.id.in_(suite_ids), TestSuite.deleted_at.is_(None))).all())
        if found != suite_ids:
            raise AppError(422, "EXECUTION_SET_MEMBER_INVALID", f"目录不存在或不属于当前项目：{sorted(suite_ids - found)}")


def _replace_members(db: Session, exec_set: TestExecutionSet, members: list[ExecutionSetMemberIn]) -> None:
    seen: set[tuple[str, int]] = set()
    db.query(TestExecutionSetMember).filter(TestExecutionSetMember.set_id == exec_set.id).delete()
    order = 0
    for m in members:
        key = ("case", m.case_id) if m.case_id else ("suite", m.suite_id)
        if key in seen:
            continue
        seen.add(key)  # type: ignore[arg-type]
        db.add(TestExecutionSetMember(set_id=exec_set.id, case_id=m.case_id, suite_id=m.suite_id,
                                      include_children=m.include_children, sort_order=order))
        order += 1


def _to_out(db: Session, project_id: int, row: TestExecutionSet) -> ExecutionSetOut:
    member_count = db.scalar(select(func.count()).select_from(TestExecutionSetMember).where(TestExecutionSetMember.set_id == row.id)) or 0
    out = ExecutionSetOut.model_validate(row)
    out.member_count = member_count
    out.case_count = len(expand_execution_set(db, project_id, row.id))
    return out


class ExecutionSetService:
    @staticmethod
    def list_sets(db: Session, auth: AuthContext, project_id: int, *, include_archived: bool = False) -> list[ExecutionSetOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(TestExecutionSet).where(TestExecutionSet.project_id == project_id)
        if not include_archived:
            stmt = stmt.where(TestExecutionSet.archived_at.is_(None))
        return [_to_out(db, project_id, r) for r in db.scalars(stmt.order_by(TestExecutionSet.id.desc())).all()]

    @staticmethod
    def get_set(db: Session, auth: AuthContext, project_id: int, set_id: int) -> ExecutionSetDetailOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        row = _load(db, project_id, set_id)
        members = db.scalars(select(TestExecutionSetMember).where(TestExecutionSetMember.set_id == set_id)
                             .order_by(TestExecutionSetMember.sort_order)).all()
        cases = {c.id: c for c in db.scalars(select(TestCase).where(TestCase.id.in_([m.case_id for m in members if m.case_id]))).all()}
        suites = dict(db.execute(select(TestSuite.id, TestSuite.name).where(TestSuite.id.in_([m.suite_id for m in members if m.suite_id]))).all())
        out_members = []
        for m in members:
            mo = ExecutionSetMemberOut.model_validate(m)
            if m.case_id:
                c = cases.get(m.case_id)
                mo.label = f"{case_key(c)} {c.title}" if c and c.deleted_at is None else f"用例 #{m.case_id}（已删除）"
            else:
                mo.label = f"目录：{suites.get(m.suite_id, f'#{m.suite_id}')}{'（含子目录）' if m.include_children else ''}"
            out_members.append(mo)
        base = _to_out(db, project_id, row)
        return ExecutionSetDetailOut(**base.model_dump(), members=out_members)

    @staticmethod
    def create_set(db: Session, auth: AuthContext, project_id: int, body: ExecutionSetCreate) -> ExecutionSetDetailOut:
        require_project_role(db, auth, project_id, min_role="tester")
        _validate_members(db, project_id, body.members)
        row = TestExecutionSet(project_id=project_id, name=body.name.strip(), description=body.description, created_by=auth.user_id)
        db.add(row)
        db.flush()
        _replace_members(db, row, body.members)
        db.commit()
        return ExecutionSetService.get_set(db, auth, project_id, row.id)

    @staticmethod
    def update_set(db: Session, auth: AuthContext, project_id: int, set_id: int, body: ExecutionSetUpdate) -> ExecutionSetDetailOut:
        require_project_role(db, auth, project_id, min_role="tester")
        row = _load(db, project_id, set_id)
        if body.expected_version is not None and body.expected_version != row.version:
            raise AppError(409, "EXECUTION_SET_VERSION_CONFLICT", "执行集已被他人修改，请刷新后重试")
        if body.name is not None:
            row.name = body.name.strip()
        if body.description is not None:
            row.description = body.description
        if body.members is not None:
            _validate_members(db, project_id, body.members)
            _replace_members(db, row, body.members)
        row.version += 1
        db.commit()
        return ExecutionSetService.get_set(db, auth, project_id, set_id)

    @staticmethod
    def set_archived(db: Session, auth: AuthContext, project_id: int, set_id: int, archived: bool) -> ExecutionSetOut:
        require_project_role(db, auth, project_id, min_role="tester")
        row = _load(db, project_id, set_id)
        row.archived_at = datetime.now(UTC) if archived else None
        db.commit()
        return _to_out(db, project_id, row)
