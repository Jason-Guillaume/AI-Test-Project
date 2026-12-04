"""测试套件树形组织、用例编排与执行服务。"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.models import TestRun
from app.modules.execution.schemas import TestRunOut
from app.modules.system.service import record_audit
from app.modules.test_management.models import TestCase, TestSuite
from app.modules.test_management.schemas.suites_plans import (
    ExecuteRequest,
    TestSuiteCreate,
    TestSuiteOut,
    TestSuiteReorderCasesRequest,
    TestSuiteTreeNode,
    TestSuiteUpdate,
)


class SuiteService:
    """测试套件树、CRUD、用例编排与运行历史服务。"""

    @staticmethod
    def _validate_parent(db: Session, project_id: int, parent_id: int | None, self_id: int | None = None) -> None:
        if parent_id is None:
            return
        if self_id is not None and parent_id == self_id:
            raise AppError(400, "INVALID_PARENT_SUITE", "测试套件不能将自身设为父套件")
        parent = db.scalar(
            select(TestSuite).where(
                TestSuite.id == parent_id, TestSuite.project_id == project_id, TestSuite.deleted_at.is_(None)
            )
        )
        if parent is None:
            raise AppError(404, "PARENT_SUITE_NOT_FOUND", "父级测试套件不存在")
        cursor = parent.parent_id
        while cursor is not None:
            if self_id is not None and cursor == self_id:
                raise AppError(400, "SUITE_CYCLE_DETECTED", "测试套件层级存在循环引用")
            cursor = db.scalar(select(TestSuite.parent_id).where(TestSuite.id == cursor))

    @staticmethod
    def list_suites(db: Session, auth: AuthContext, project_id: int) -> list[TestSuiteOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(TestSuite)
            .where(TestSuite.project_id == project_id, TestSuite.deleted_at.is_(None))
            .order_by(TestSuite.sort_order.asc(), TestSuite.id.asc())
        ).all()
        return [TestSuiteOut.model_validate(s) for s in rows]

    @staticmethod
    def get_suite_tree(db: Session, auth: AuthContext, project_id: int) -> list[TestSuiteTreeNode]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(TestSuite)
            .where(TestSuite.project_id == project_id, TestSuite.deleted_at.is_(None))
            .order_by(TestSuite.sort_order.asc(), TestSuite.id.asc())
        ).all()
        counts = dict(
            db.execute(
                select(TestCase.suite_id, func.count(TestCase.id))
                .where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None), TestCase.suite_id.is_not(None))
                .group_by(TestCase.suite_id)
            ).all()
        )
        nodes: dict[int, TestSuiteTreeNode] = {}
        for r in rows:
            node = TestSuiteTreeNode.model_validate(r)
            node.case_count = int(counts.get(r.id, 0))
            nodes[r.id] = node
        roots: list[TestSuiteTreeNode] = []
        for r in rows:
            node = nodes[r.id]
            if r.parent_id and r.parent_id in nodes:
                nodes[r.parent_id].children.append(node)
            else:
                roots.append(node)
        return roots

    @staticmethod
    def create_suite(db: Session, auth: AuthContext, project_id: int, body: TestSuiteCreate) -> TestSuiteOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        SuiteService._validate_parent(db, project_id, body.parent_id)
        suite = TestSuite(project_id=project_id, **body.model_dump())
        suite.name = suite.name.strip()
        db.add(suite)
        db.flush()
        record_audit(
            db,
            action="test_suite.create",
            resource_type="test_suite",
            resource_id=suite.id,
            summary=f"创建测试套件：{suite.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(suite)
        return TestSuiteOut.model_validate(suite)

    @staticmethod
    def update_suite(
        db: Session, auth: AuthContext, project_id: int, suite_id: int, body: TestSuiteUpdate
    ) -> TestSuiteOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        suite = db.scalar(
            select(TestSuite).where(
                TestSuite.id == suite_id, TestSuite.project_id == project_id, TestSuite.deleted_at.is_(None)
            )
        )
        if suite is None:
            raise AppError(404, "SUITE_NOT_FOUND", "测试套件不存在")
        data = body.model_dump(exclude_unset=True)
        if "parent_id" in data:
            SuiteService._validate_parent(db, project_id, data["parent_id"], self_id=suite_id)
        for k, v in data.items():
            setattr(suite, k, v.strip() if k == "name" and isinstance(v, str) else v)
        record_audit(
            db,
            action="test_suite.update",
            resource_type="test_suite",
            resource_id=suite.id,
            summary=f"更新测试套件：{suite.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(suite)
        return TestSuiteOut.model_validate(suite)

    @staticmethod
    def delete_suite(db: Session, auth: AuthContext, project_id: int, suite_id: int) -> dict[str, int]:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        suite = db.scalar(
            select(TestSuite).where(
                TestSuite.id == suite_id, TestSuite.project_id == project_id, TestSuite.deleted_at.is_(None)
            )
        )
        if suite is None:
            raise AppError(404, "SUITE_NOT_FOUND", "测试套件不存在")
        suite.deleted_at = datetime.now(UTC)
        record_audit(
            db,
            action="test_suite.delete",
            resource_type="test_suite",
            resource_id=suite.id,
            summary=f"软删除测试套件：{suite.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        return {"deleted": 1}

    @staticmethod
    def reorder_cases(
        db: Session, auth: AuthContext, project_id: int, suite_id: int, body: TestSuiteReorderCasesRequest
    ) -> dict[str, int]:
        """编排套件内测试用例的执行顺序。"""
        require_project_role(db, auth, project_id, min_role="tester")
        suite = db.scalar(
            select(TestSuite).where(
                TestSuite.id == suite_id, TestSuite.project_id == project_id, TestSuite.deleted_at.is_(None)
            )
        )
        if suite is None:
            raise AppError(404, "SUITE_NOT_FOUND", "测试套件不存在")
        cases = {
            c.id: c
            for c in db.scalars(
                select(TestCase).where(
                    TestCase.project_id == project_id,
                    TestCase.id.in_(body.case_ids),
                    TestCase.deleted_at.is_(None),
                )
            ).all()
        }
        updated = 0
        for order, cid in enumerate(body.case_ids, start=1):
            case = cases.get(cid)
            if case is not None:
                case.suite_id = suite_id
                case.sort_order = order
                updated += 1
        db.commit()
        return {"reordered": updated}

    @staticmethod
    def list_suite_runs(db: Session, auth: AuthContext, project_id: int, suite_id: int) -> list[TestRunOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        suite = db.scalar(select(TestSuite).where(TestSuite.id == suite_id, TestSuite.project_id == project_id))
        if suite is None:
            raise AppError(404, "SUITE_NOT_FOUND", "测试套件不存在")
        rows = db.scalars(
            select(TestRun)
            .where(TestRun.project_id == project_id, TestRun.suite_id == suite_id)
            .order_by(TestRun.id.desc())
        ).all()
        return [TestRunOut.model_validate(r) for r in rows]

    @staticmethod
    def execute_suite(
        db: Session, auth: AuthContext, project_id: int, suite_id: int, body: ExecuteRequest
    ) -> TestRunOut:
        """执行测试套件，接入统一任务执行协议。"""
        from app.modules.test_management.services.collection_executor_service import CollectionExecutorService

        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        suite = db.scalar(
            select(TestSuite).where(
                TestSuite.id == suite_id, TestSuite.project_id == project_id, TestSuite.deleted_at.is_(None)
            )
        )
        if suite is None:
            raise AppError(404, "SUITE_NOT_FOUND", "测试套件不存在")
        cases = db.scalars(
            select(TestCase)
            .where(
                TestCase.suite_id == suite_id,
                TestCase.project_id == project_id,
                TestCase.deleted_at.is_(None),
                TestCase.archived_at.is_(None),
            )
            .order_by(TestCase.sort_order.asc(), TestCase.id.asc())
        ).all()
        eff_body = body.model_copy(
            update={
                "execution_mode": body.execution_mode or suite.execution_mode,
                "max_concurrency": body.max_concurrency or suite.max_concurrency,
            }
        )
        return CollectionExecutorService.run_collection(
            db,
            org_id=org_id,
            project_id=project_id,
            user_id=auth.user_id,
            run_name=f"套件执行：{suite.name}",
            run_type="api",
            cases=list(cases),
            scenarios=[],
            body=eff_body,
            suite_id=suite.id,
        )
