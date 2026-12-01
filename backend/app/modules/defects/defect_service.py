"""缺陷主生命周期服务：CRUD、服务端状态机流转、批量修改、删除恢复与软删除注册契约。"""
from __future__ import annotations

import re
from datetime import UTC, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.defects.models import Defect, DefectComment, DefectShareItem
from app.modules.defects.schemas import (
    DefectBatchUpdateRequest,
    DefectCreate,
    DefectOut,
    DefectTransitionRequest,
    DefectUpdate,
)
from app.modules.defects.state_machine import (
    ACTION_TARGET_STATUS,
    get_allowed_next_statuses,
    validate_status_transition,
)
from app.modules.execution.models import TestResult, TestRun
from app.modules.notifications.notification_service import NotificationService
from app.modules.projects.models import Project
from app.modules.recycle_bin.recycle_service import RecycleBinService
from app.modules.recycle_bin.registry import (
    PurgeCheckResult,
    RestoreCheckResult,
    RestoreOutcome,
    soft_delete_registry,
)
from app.modules.system.service import record_audit
from app.modules.test_management.models import TestCase, TestPlan


def to_defect_out(defect: Defect) -> DefectOut:
    """将 Defect ORM 转换为响应模型并附带当前合法的下一状态列表。"""
    out = DefectOut.model_validate(defect)
    out.allowed_next_statuses = get_allowed_next_statuses(defect.status)
    return out


class DefectService:
    """缺陷核心 CRUD、状态机流转与批量管理服务。"""

    @staticmethod
    def next_defect_key(db: Session, project_id: int) -> str:
        """生成项目内唯一递增缺陷编号（避免软删除/重命名导致编号冲突）。"""
        project = db.get(Project, project_id)
        prefix = project.key if project else f"P{project_id}"
        keys = db.scalars(select(Defect.defect_key).where(Defect.project_id == project_id)).all()
        max_seq = 0
        pattern = re.compile(rf"^{re.escape(prefix)}-BUG-(\d+)$")
        for key in keys:
            m = pattern.match(key or "")
            if m:
                max_seq = max(max_seq, int(m.group(1)))
        return f"{prefix}-BUG-{max_seq + 1:04d}"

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
            case = db.scalar(select(TestCase.id).where(TestCase.id == linked_case_id, TestCase.project_id == project_id))
            if case is None:
                raise AppError(404, "LINKED_CASE_NOT_FOUND", "关联的测试用例不存在或不属于当前项目")
        if linked_plan_id is not None:
            plan = db.scalar(select(TestPlan.id).where(TestPlan.id == linked_plan_id, TestPlan.project_id == project_id))
            if plan is None:
                raise AppError(404, "LINKED_PLAN_NOT_FOUND", "关联的测试计划不存在或不属于当前项目")
        if linked_run_id is not None:
            run = db.scalar(select(TestRun.id).where(TestRun.id == linked_run_id, TestRun.project_id == project_id))
            if run is None:
                raise AppError(404, "LINKED_RUN_NOT_FOUND", "关联的测试运行不存在或不属于当前项目")
        if linked_result_id is not None:
            res = db.scalar(select(TestResult.id).where(TestResult.id == linked_result_id, TestResult.project_id == project_id))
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
        rows = db.scalars(stmt.order_by(Defect.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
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

    @staticmethod
    def transition_defect(
        db: Session, auth: AuthContext, project_id: int, defect_id: int, body: DefectTransitionRequest
    ) -> DefectOut:
        """显式缺陷工作流动作（分配/确认/处理/修复/复测/关闭/重新打开/拒绝）。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        defect = db.scalar(
            select(Defect).where(Defect.id == defect_id, Defect.project_id == project_id, Defect.deleted_at.is_(None))
        )
        if defect is None:
            raise AppError(404, "DEFECT_NOT_FOUND", "缺陷不存在")

        old_status = defect.status
        target_status = ACTION_TARGET_STATUS[body.action]
        changes: dict[str, dict[str, object]] = {}

        if body.action == "assign" and body.assignee_user_id is None:
            raise AppError(400, "ASSIGNEE_REQUIRED", "分配操作必须指定负责人")

        if target_status is not None:
            validate_status_transition(old_status, target_status)
            if target_status != old_status:
                changes["status"] = {"old": old_status, "new": target_status}
                defect.status = target_status

        if body.assignee_user_id is not None and body.assignee_user_id != defect.assignee_user_id:
            changes["assignee_user_id"] = {"old": defect.assignee_user_id, "new": body.assignee_user_id}
            defect.assignee_user_id = body.assignee_user_id

        if body.fix_record is not None and body.fix_record != defect.fix_record:
            changes["fix_record"] = {"old": defect.fix_record, "new": body.fix_record}
            defect.fix_record = body.fix_record

        action_labels = {
            "assign": "分配负责人",
            "confirm": "确认缺陷",
            "start": "开始处理",
            "fix": "标记已修复",
            "retest": "提交待复测",
            "close": "关闭缺陷",
            "reopen": "重新打开缺陷",
            "reject": "拒绝缺陷",
        }
        note = f"执行动作「{action_labels[body.action]}」"
        if "status" in changes:
            note += f"：{old_status} -> {defect.status}"
        if body.comment.strip():
            note += f"；备注：{body.comment.strip()}"

        db.add(
            DefectComment(
                defect_id=defect.id,
                author_user_id=auth.user_id,
                author_name=auth.username,
                content=note,
                is_system_event=True,
                event_type="assign" if body.action == "assign" else "status_change",
                field_changes=changes or None,
            )
        )
        record_audit(
            db,
            action=f"defect.{body.action}",
            resource_type="defect",
            resource_id=defect.id,
            summary=f"{defect.defect_key} {note}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
            detail=changes or None,
        )
        db.commit()
        db.refresh(defect)

        if "status" in changes:
            NotificationService.dispatch_event_safe(
                project_id=project_id,
                event_type="defect_status_changed",
                title=f"缺陷状态变更：{defect.defect_key} -> {defect.status}",
                content=f"{auth.username} 对缺陷「{defect.title}」执行了「{action_labels[body.action]}」（{old_status} -> {defect.status}）。",
                resource_type="defect",
                resource_id=defect.id,
            )
        return to_defect_out(defect)

    @staticmethod
    def batch_update(
        db: Session, auth: AuthContext, project_id: int, body: DefectBatchUpdateRequest
    ) -> dict[str, int]:
        """批量修改缺陷属性；如包含状态修改则逐条走状态机校验，任何一条非法则整批回滚拒绝。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        rows = db.scalars(
            select(Defect).where(
                Defect.project_id == project_id,
                Defect.id.in_(body.defect_ids),
                Defect.deleted_at.is_(None),
            )
        ).all()
        if not rows:
            raise AppError(404, "DEFECTS_NOT_FOUND", "未找到可修改的有效缺陷")

        # 前置校验全部状态流转合法性，避免部分写入
        if body.status is not None:
            for d in rows:
                validate_status_transition(d.status, body.status)

        changed_status_items: list[tuple[int, str, str, str]] = []
        for d in rows:
            changes: dict[str, dict[str, object]] = {}
            for field_name in ("module_name", "category", "severity", "priority", "assignee_user_id", "status"):
                val = getattr(body, field_name)
                if val is not None and getattr(d, field_name) != val:
                    changes[field_name] = {"old": getattr(d, field_name), "new": val}
                    if field_name == "status":
                        changed_status_items.append((d.id, d.defect_key, d.status, val))
                    setattr(d, field_name, val)
            if changes:
                msg = f"批量修改字段：{', '.join(sorted(changes.keys()))}"
                if body.comment.strip():
                    msg += f"；备注：{body.comment.strip()}"
                db.add(
                    DefectComment(
                        defect_id=d.id,
                        author_user_id=auth.user_id,
                        author_name=auth.username,
                        content=msg,
                        is_system_event=True,
                        event_type="status_change" if "status" in changes else "field_update",
                        field_changes=changes,
                    )
                )

        record_audit(
            db,
            action="defect.batch_update",
            resource_type="defect",
            resource_id=project_id,
            summary=f"批量修改 {len(rows)} 条缺陷",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()

        for did, dkey, old_st, new_st in changed_status_items:
            NotificationService.dispatch_event_safe(
                project_id=project_id,
                event_type="defect_status_changed",
                title=f"缺陷状态批量变更：{dkey} -> {new_st}",
                content=f"{auth.username} 批量将缺陷 {dkey} 从「{old_st}」更新为「{new_st}」。",
                resource_type="defect",
                resource_id=did,
            )
        return {"affected": len(rows)}

    @staticmethod
    def batch_delete_or_restore(
        db: Session,
        auth: AuthContext,
        project_id: int,
        defect_ids: list[int],
        *,
        restore: bool = False,
        reason: str = "",
        source: str = "defect_batch_action",
    ) -> dict[str, int]:
        """批量软删除（自动登记统一回收站）或批量恢复。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        rows = db.scalars(select(Defect).where(Defect.project_id == project_id, Defect.id.in_(defect_ids))).all()
        now = datetime.now(UTC)
        affected = 0
        for d in rows:
            if restore:
                if d.deleted_at is not None:
                    d.deleted_at = None
                    d.deleted_by = None
                    d.delete_source = ""
                    d.delete_reason = ""
                    RecycleBinService.mark_restored_by_resource(
                        db,
                        project_id=project_id,
                        resource_type="defect",
                        resource_id=d.id,
                        restored_by=auth.user_id,
                    )
                    affected += 1
            else:
                if d.deleted_at is None:
                    d.deleted_at = now
                    d.deleted_by = auth.user_id
                    d.delete_source = source
                    d.delete_reason = reason
                    RecycleBinService.record_soft_delete(
                        db,
                        organization_id=org_id,
                        project_id=project_id,
                        resource_type="defect",
                        resource_id=d.id,
                        resource_key=d.defect_key,
                        resource_name=d.title,
                        deleted_by=auth.user_id,
                        deleted_by_name=auth.username,
                        delete_source=source,
                        delete_reason=reason,
                        snapshot_json={
                            "defect_key": d.defect_key,
                            "status": d.status,
                            "severity": d.severity,
                            "priority": d.priority,
                        },
                    )
                    affected += 1

        record_audit(
            db,
            action="defect.batch_restore" if restore else "defect.batch_delete",
            resource_type="defect",
            resource_id=project_id,
            summary=f"{'批量恢复' if restore else '批量删除'}缺陷 {affected} 条",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        return {"affected": affected}


class DefectSoftDeleteHandler:
    """缺陷模块软删除注册契约实现（供统一回收站调用，禁止回收站直接操作 Defect ORM）。"""

    resource_type = "defect"

    def check_restore(self, db: Session, *, project_id: int, resource_id: int) -> RestoreCheckResult:
        defect = db.scalar(select(Defect).where(Defect.id == resource_id, Defect.project_id == project_id))
        if defect is None:
            return RestoreCheckResult(can_restore=False, conflict_reason="缺陷记录已不存在")
        conflict = db.scalar(
            select(Defect.id).where(
                Defect.project_id == project_id,
                Defect.defect_key == defect.defect_key,
                Defect.id != defect.id,
                Defect.deleted_at.is_(None),
            )
        )
        if conflict is not None:
            return RestoreCheckResult(
                can_restore=False,
                conflict_reason=f"缺陷编号 {defect.defect_key} 与现有有效缺陷冲突",
            )
        return RestoreCheckResult(can_restore=True)

    def restore(
        self, db: Session, *, project_id: int, resource_id: int, conflict_strategy: str = "reject"
    ) -> RestoreOutcome:
        defect = db.scalar(select(Defect).where(Defect.id == resource_id, Defect.project_id == project_id))
        if defect is None:
            return RestoreOutcome(restored=False, detail="缺陷记录不存在")

        check = self.check_restore(db, project_id=project_id, resource_id=resource_id)
        renamed_key = ""
        if not check.can_restore:
            if conflict_strategy != "rename":
                return RestoreOutcome(restored=False, detail=check.conflict_reason)
            renamed_key = DefectService.next_defect_key(db, project_id)
            defect.defect_key = renamed_key

        defect.deleted_at = None
        defect.deleted_by = None
        defect.delete_source = ""
        defect.delete_reason = ""
        db.flush()
        return RestoreOutcome(restored=True, renamed_key=renamed_key)

    def check_purge(self, db: Session, *, project_id: int, resource_id: int) -> PurgeCheckResult:
        pending_share = db.scalar(
            select(DefectShareItem.id).where(
                DefectShareItem.defect_id == resource_id,
                DefectShareItem.writeback_status == "pending_review",
            )
        )
        if pending_share is not None:
            return PurgeCheckResult(
                can_purge=False,
                blocking_reasons=["该缺陷存在待审核的飞书外部回写提案，请先完成审核或拒绝"],
            )
        return PurgeCheckResult(can_purge=True)

    def purge(self, db: Session, *, project_id: int, resource_id: int) -> bool:
        defect = db.scalar(select(Defect).where(Defect.id == resource_id, Defect.project_id == project_id))
        if defect is None:
            return False
        db.delete(defect)
        db.flush()
        return True


soft_delete_registry.register(DefectSoftDeleteHandler())
