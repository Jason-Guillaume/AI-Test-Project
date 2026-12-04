"""缺陷主生命周期服务：核心 CRUD 与关联校验（状态流转与回收站契约由 defect_lifecycle_service 承载并在此兼容导出）。"""
from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.defects.defect_lifecycle_service import (
    DefectLifecycleMixin,
    DefectSoftDeleteHandler,
    next_defect_key,
    to_defect_out,
)
from app.modules.defects.models import Defect, DefectComment
from app.modules.defects.schemas import DefectCreate, DefectOut, DefectUpdate
from app.modules.defects.state_machine import validate_status_transition
from app.modules.execution.models import TestResult, TestRun
from app.modules.notifications.notification_service import NotificationService
from app.modules.system.service import record_audit
from app.modules.test_management.models import TestCase, TestPlan

__all__ = ["DefectService", "DefectSoftDeleteHandler", "to_defect_out"]

_DEFECT_SORT_COLUMNS = {
    "id": Defect.id,
    "title": Defect.title,
    "severity": Defect.severity,
    "priority": Defect.priority,
    "status": Defect.status,
    "updated_at": Defect.updated_at,
}


class DefectService(DefectLifecycleMixin):
    """缺陷核心 CRUD、状态机流转与批量管理服务。"""

    next_defect_key = staticmethod(next_defect_key)

    @staticmethod
    def _validate_links(
        db: Session,
        project_id: int,
        *,
        linked_case_id: int | None = None,
        linked_plan_id: int | None = None,
        linked_run_id: int | None = None,
        linked_result_id: int | None = None,
    ) -> None:
        """校验关联的用例、测试计划、运行与结果必须属于当前项目，防止跨项目越权关联。"""
        if linked_case_id is not None:
            case = db.scalar(
                select(TestCase.id).where(TestCase.id == linked_case_id, TestCase.project_id == project_id)
            )
            if case is None:
                raise AppError(404, "LINKED_CASE_NOT_FOUND", "关联的测试用例不存在或不属于当前项目")
        if linked_plan_id is not None:
            plan = db.scalar(
                select(TestPlan.id).where(TestPlan.id == linked_plan_id, TestPlan.project_id == project_id)
            )
            if plan is None:
                raise AppError(404, "LINKED_PLAN_NOT_FOUND", "关联的测试计划不存在或不属于当前项目")
        if linked_run_id is not None:
            run = db.scalar(
                select(TestRun.id).where(TestRun.id == linked_run_id, TestRun.project_id == project_id)
            )
            if run is None:
                raise AppError(404, "LINKED_RUN_NOT_FOUND", "关联的测试运行不存在或不属于当前项目")
        if linked_result_id is not None:
            res = db.scalar(
                select(TestResult.id).where(TestResult.id == linked_result_id, TestResult.project_id == project_id)
            )
            if res is None:
                raise AppError(404, "LINKED_RESULT_NOT_FOUND", "关联的测试结果不存在或不属于当前项目")

    @staticmethod
    def list_defects(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        page: int,
        page_size: int,
        status_filter: str | None = None,
        severity: str | None = None,
        priority: str | None = None,
        category: str | None = None,
        assignee_user_id: int | None = None,
        reporter_user_id: int | None = None,
        linked_case_id: int | None = None,
        linked_plan_id: int | None = None,
        linked_run_id: int | None = None,
        keyword: str | None = None,
        sort_by: str = "id",
        sort_order: str = "desc",
    ) -> PaginatedResponse[DefectOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(Defect).where(Defect.project_id == project_id, Defect.deleted_at.is_(None))
        if status_filter:
            stmt = stmt.where(Defect.status == status_filter)
        if severity:
            stmt = stmt.where(Defect.severity == severity)
        if priority:
            stmt = stmt.where(Defect.priority == priority)
        if category:
            stmt = stmt.where(Defect.category == category)
        if assignee_user_id is not None:
            stmt = stmt.where(Defect.assignee_user_id == assignee_user_id)
        if reporter_user_id is not None:
            stmt = stmt.where(Defect.reporter_user_id == reporter_user_id)
        if linked_case_id is not None:
            stmt = stmt.where(Defect.linked_case_id == linked_case_id)
        if linked_plan_id is not None:
            stmt = stmt.where(Defect.linked_plan_id == linked_plan_id)
        if linked_run_id is not None:
            stmt = stmt.where(Defect.linked_run_id == linked_run_id)
        if keyword and keyword.strip():
            pattern = f"%{keyword.strip()}%"
            stmt = stmt.where(
                or_(
                    Defect.title.ilike(pattern),
                    Defect.defect_key.ilike(pattern),
                    Defect.module_name.ilike(pattern),
                )
            )
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        sort_col = _DEFECT_SORT_COLUMNS.get(sort_by, Defect.id)
        primary_order = sort_col.asc() if sort_order == "asc" else sort_col.desc()
        rows = db.scalars(
            stmt.order_by(primary_order, Defect.id.desc()).offset((page - 1) * page_size).limit(page_size)
        ).all()
        return PaginatedResponse(items=[to_defect_out(d) for d in rows], total=total, page=page, page_size=page_size)

    @staticmethod
    def get_defect(db: Session, auth: AuthContext, project_id: int, defect_id: int) -> DefectOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        defect = db.scalar(
            select(Defect).where(Defect.id == defect_id, Defect.project_id == project_id, Defect.deleted_at.is_(None))
        )
        if defect is None:
            raise AppError(404, "DEFECT_NOT_FOUND", "缺陷不存在")
        return to_defect_out(defect)

    @staticmethod
    def create_defect(db: Session, auth: AuthContext, project_id: int, body: DefectCreate) -> DefectOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        DefectService._validate_links(
            db,
            project_id,
            linked_case_id=body.linked_case_id,
            linked_plan_id=body.linked_plan_id,
            linked_run_id=body.linked_run_id,
            linked_result_id=body.linked_result_id,
        )
        defect = Defect(
            project_id=project_id,
            defect_key=DefectService.next_defect_key(db, project_id),
            reporter_user_id=auth.user_id,
            **body.model_dump(),
        )
        db.add(defect)
        db.flush()
        db.add(
            DefectComment(
                defect_id=defect.id,
                author_user_id=auth.user_id,
                author_name=auth.username,
                content=f"创建缺陷 {defect.defect_key}",
                is_system_event=True,
                event_type="created",
            )
        )
        record_audit(
            db,
            action="defect.create",
            resource_type="defect",
            resource_id=defect.id,
            summary=f"创建缺陷：{defect.defect_key} {defect.title}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(defect)
        return to_defect_out(defect)

    @staticmethod
    def update_defect(db: Session, auth: AuthContext, project_id: int, defect_id: int, body: DefectUpdate) -> DefectOut:
        """更新缺陷字段；若包含 status 字段则强制通过服务端状态机验证。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        defect = db.scalar(
            select(Defect).where(Defect.id == defect_id, Defect.project_id == project_id, Defect.deleted_at.is_(None))
        )
        if defect is None:
            raise AppError(404, "DEFECT_NOT_FOUND", "缺陷不存在")

        updates = body.model_dump(exclude_unset=True)
        transition_comment = updates.pop("transition_comment", None)
        DefectService._validate_links(
            db,
            project_id,
            linked_case_id=updates.get("linked_case_id"),
            linked_plan_id=updates.get("linked_plan_id"),
            linked_run_id=updates.get("linked_run_id"),
            linked_result_id=updates.get("linked_result_id"),
        )

        old_status = defect.status
        if "status" in updates and updates["status"] is not None:
            validate_status_transition(old_status, updates["status"])

        changes: dict[str, dict[str, object]] = {}
        for field_name, new_val in updates.items():
            old_val = getattr(defect, field_name)
            if old_val != new_val:
                changes[field_name] = {"old": old_val, "new": new_val}
                setattr(defect, field_name, new_val)

        status_changed = "status" in changes
        if changes:
            event_type = "status_change" if status_changed else "field_update"
            summary_text = (
                f"状态变更：{old_status} -> {defect.status}"
                if status_changed
                else f"更新字段：{', '.join(sorted(changes.keys()))}"
            )
            if transition_comment:
                summary_text = f"{summary_text}；说明：{transition_comment}"
            db.add(
                DefectComment(
                    defect_id=defect.id,
                    author_user_id=auth.user_id,
                    author_name=auth.username,
                    content=summary_text,
                    is_system_event=True,
                    event_type=event_type,
                    field_changes=changes,
                )
            )

        record_audit(
            db,
            action="defect.update",
            resource_type="defect",
            resource_id=defect.id,
            summary=f"更新缺陷：{defect.defect_key}（{defect.status}）",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
            detail=changes or None,
        )
        db.commit()
        db.refresh(defect)

        if status_changed:
            NotificationService.dispatch_event_safe(
                project_id=project_id,
                event_type="defect_status_changed",
                title=f"缺陷状态变更：{defect.defect_key} -> {defect.status}",
                content=f"缺陷「{defect.title}」由 {auth.username} 从「{old_status}」流转至「{defect.status}」。",
                resource_type="defect",
                resource_id=defect.id,
            )
        return to_defect_out(defect)
