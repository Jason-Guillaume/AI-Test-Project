"""测试管理核心资产软删除统一注册契约实现（test_case / test_requirement / test_point / business_scenario）。

遵循单向依赖边界：由 test_management 向 recycle_bin 注册自身处理器，
禁止 recycle_bin 反向导入或直接操作测试管理 ORM 表。
"""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.recycle_bin.registry import (
    PurgeCheckResult,
    RestoreCheckResult,
    RestoreOutcome,
    soft_delete_registry,
)
from app.modules.test_management.models import (
    BusinessScenario,
    TestCase,
    TestPoint,
    TestRequirement,
    TestSuite,
)


class TestCaseSoftDeleteHandler:
    """测试用例软删除与回收站契约处理器。"""

    resource_type = "test_case"

    def check_restore(self, db: Session, *, project_id: int, resource_id: int) -> RestoreCheckResult:
        case = db.scalar(select(TestCase).where(TestCase.id == resource_id, TestCase.project_id == project_id))
        if case is None:
            return RestoreCheckResult(can_restore=False, conflict_reason="测试用例记录已不存在")
        missing: list[str] = []
        if case.suite_id is not None:
            suite = db.scalar(
                select(TestSuite.id).where(
                    TestSuite.id == case.suite_id,
                    TestSuite.project_id == project_id,
                    TestSuite.deleted_at.is_(None),
                )
            )
            if suite is None:
                missing.append(f"关联测试套件 #{case.suite_id} 已删除，请先恢复对应套件")
        return RestoreCheckResult(can_restore=not missing, missing_dependencies=missing)

    def restore(
        self, db: Session, *, project_id: int, resource_id: int, conflict_strategy: str = "reject"
    ) -> RestoreOutcome:
        case = db.scalar(select(TestCase).where(TestCase.id == resource_id, TestCase.project_id == project_id))
        if case is None:
            return RestoreOutcome(restored=False, detail="测试用例记录不存在")
        case.deleted_at = None
        db.flush()
        return RestoreOutcome(restored=True)

    def check_purge(self, db: Session, *, project_id: int, resource_id: int) -> PurgeCheckResult:
        case = db.scalar(select(TestCase.id).where(TestCase.id == resource_id, TestCase.project_id == project_id))
        if case is None:
            return PurgeCheckResult(can_purge=False, blocking_reasons=["测试用例记录已不存在"])
        return PurgeCheckResult(can_purge=True)

    def purge(self, db: Session, *, project_id: int, resource_id: int) -> bool:
        case = db.scalar(select(TestCase).where(TestCase.id == resource_id, TestCase.project_id == project_id))
        if case is None:
            return False
        db.delete(case)
        db.flush()
        return True


class TestRequirementSoftDeleteHandler:
    """测试需求软删除与回收站契约处理器。"""

    resource_type = "test_requirement"

    def check_restore(self, db: Session, *, project_id: int, resource_id: int) -> RestoreCheckResult:
        req = db.scalar(
            select(TestRequirement).where(TestRequirement.id == resource_id, TestRequirement.project_id == project_id)
        )
        if req is None:
            return RestoreCheckResult(can_restore=False, conflict_reason="测试需求记录已不存在")
        dup = db.scalar(
            select(TestRequirement.id).where(
                TestRequirement.project_id == project_id,
                TestRequirement.code == req.code,
                TestRequirement.id != req.id,
                TestRequirement.deleted_at.is_(None),
            )
        )
        if dup is not None:
            return RestoreCheckResult(
                can_restore=False,
                conflict_reason=f"需求编号 {req.code} 与现有有效需求冲突",
            )
        return RestoreCheckResult(can_restore=True)

    def restore(
        self, db: Session, *, project_id: int, resource_id: int, conflict_strategy: str = "reject"
    ) -> RestoreOutcome:
        req = db.scalar(
            select(TestRequirement).where(TestRequirement.id == resource_id, TestRequirement.project_id == project_id)
        )
        if req is None:
            return RestoreOutcome(restored=False, detail="测试需求记录不存在")
        check = self.check_restore(db, project_id=project_id, resource_id=resource_id)
        renamed_key = ""
        if not check.can_restore:
            if conflict_strategy != "rename":
                return RestoreOutcome(restored=False, detail=check.conflict_reason)
            suffix = 1
            candidate = f"{req.code}-R{req.id}"
            while db.scalar(
                select(TestRequirement.id).where(
                    TestRequirement.project_id == project_id,
                    TestRequirement.code == candidate,
                    TestRequirement.deleted_at.is_(None),
                )
            ):
                suffix += 1
                candidate = f"{req.code}-R{req.id}-{suffix}"
            req.code = candidate[:80]
            renamed_key = req.code
        req.deleted_at = None
        db.flush()
        return RestoreOutcome(restored=True, renamed_key=renamed_key)

    def check_purge(self, db: Session, *, project_id: int, resource_id: int) -> PurgeCheckResult:
        active_points = (
            db.scalar(
                select(func.count(TestPoint.id)).where(
                    TestPoint.project_id == project_id,
                    TestPoint.requirement_id == resource_id,
                    TestPoint.deleted_at.is_(None),
                )
            )
            or 0
        )
        if active_points > 0:
            return PurgeCheckResult(
                can_purge=False,
                blocking_reasons=[f"存在 {active_points} 个有效测试点仍关联该需求，请先解除关联或删除"],
            )
        return PurgeCheckResult(can_purge=True)

    def purge(self, db: Session, *, project_id: int, resource_id: int) -> bool:
        req = db.scalar(
            select(TestRequirement).where(TestRequirement.id == resource_id, TestRequirement.project_id == project_id)
        )
        if req is None:
            return False
        db.delete(req)
        db.flush()
        return True


class TestPointSoftDeleteHandler:
    """测试点软删除与回收站契约处理器。"""

    resource_type = "test_point"

    def check_restore(self, db: Session, *, project_id: int, resource_id: int) -> RestoreCheckResult:
        point = db.scalar(select(TestPoint).where(TestPoint.id == resource_id, TestPoint.project_id == project_id))
        if point is None:
            return RestoreCheckResult(can_restore=False, conflict_reason="测试点记录已不存在")
        missing: list[str] = []
        if point.requirement_id is not None:
            req_ok = db.scalar(
                select(TestRequirement.id).where(
                    TestRequirement.id == point.requirement_id,
                    TestRequirement.project_id == project_id,
                    TestRequirement.deleted_at.is_(None),
                )
            )
            if req_ok is None:
                missing.append(f"关联测试需求 #{point.requirement_id} 已删除，请先恢复对应需求")
        return RestoreCheckResult(can_restore=not missing, missing_dependencies=missing)

    def restore(
        self, db: Session, *, project_id: int, resource_id: int, conflict_strategy: str = "reject"
    ) -> RestoreOutcome:
        point = db.scalar(select(TestPoint).where(TestPoint.id == resource_id, TestPoint.project_id == project_id))
        if point is None:
            return RestoreOutcome(restored=False, detail="测试点记录不存在")
        point.deleted_at = None
        db.flush()
        return RestoreOutcome(restored=True)

    def check_purge(self, db: Session, *, project_id: int, resource_id: int) -> PurgeCheckResult:
        active_cases = (
            db.scalar(
                select(func.count(TestCase.id)).where(
                    TestCase.project_id == project_id,
                    TestCase.test_point_id == resource_id,
                    TestCase.deleted_at.is_(None),
                )
            )
            or 0
        )
        if active_cases > 0:
            return PurgeCheckResult(
                can_purge=False,
                blocking_reasons=[f"存在 {active_cases} 条有效测试用例仍关联该测试点"],
            )
        return PurgeCheckResult(can_purge=True)

    def purge(self, db: Session, *, project_id: int, resource_id: int) -> bool:
        point = db.scalar(select(TestPoint).where(TestPoint.id == resource_id, TestPoint.project_id == project_id))
        if point is None:
            return False
        db.delete(point)
        db.flush()
        return True


class BusinessScenarioSoftDeleteHandler:
    """业务场景软删除与回收站契约处理器。"""

    resource_type = "business_scenario"

    def check_restore(self, db: Session, *, project_id: int, resource_id: int) -> RestoreCheckResult:
        sc = db.scalar(
            select(BusinessScenario).where(BusinessScenario.id == resource_id, BusinessScenario.project_id == project_id)
        )
        if sc is None:
            return RestoreCheckResult(can_restore=False, conflict_reason="业务场景记录已不存在")
        return RestoreCheckResult(can_restore=True)

    def restore(
        self, db: Session, *, project_id: int, resource_id: int, conflict_strategy: str = "reject"
    ) -> RestoreOutcome:
        sc = db.scalar(
            select(BusinessScenario).where(BusinessScenario.id == resource_id, BusinessScenario.project_id == project_id)
        )
        if sc is None:
            return RestoreOutcome(restored=False, detail="业务场景记录不存在")
        sc.deleted_at = None
        db.flush()
        return RestoreOutcome(restored=True)

    def check_purge(self, db: Session, *, project_id: int, resource_id: int) -> PurgeCheckResult:
        active_cases = (
            db.scalar(
                select(func.count(TestCase.id)).where(
                    TestCase.project_id == project_id,
                    TestCase.scenario_id == resource_id,
                    TestCase.deleted_at.is_(None),
                )
            )
            or 0
        )
        if active_cases > 0:
            return PurgeCheckResult(
                can_purge=False,
                blocking_reasons=[f"存在 {active_cases} 条有效测试用例仍关联该业务场景"],
            )
        return PurgeCheckResult(can_purge=True)

    def purge(self, db: Session, *, project_id: int, resource_id: int) -> bool:
        sc = db.scalar(
            select(BusinessScenario).where(BusinessScenario.id == resource_id, BusinessScenario.project_id == project_id)
        )
        if sc is None:
            return False
        db.delete(sc)
        db.flush()
        return True


for _handler in (
    TestCaseSoftDeleteHandler(),
    TestRequirementSoftDeleteHandler(),
    TestPointSoftDeleteHandler(),
    BusinessScenarioSoftDeleteHandler(),
):
    soft_delete_registry.register(_handler)
