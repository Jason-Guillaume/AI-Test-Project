"""缺陷生命周期流转、批量操作与软删除注册契约服务。"""
from __future__ import annotations

import re
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.defects.models import Defect, DefectComment, DefectShareItem
from app.modules.defects.schemas import (
    DefectBatchUpdateRequest,
    DefectOut,
    DefectTransitionRequest,
)
from app.modules.defects.state_machine import (
    ACTION_TARGET_STATUS,
    get_allowed_next_statuses,
    validate_status_transition,
)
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

_ACTION_LABELS: dict[str, str] = {
    "assign": "分配负责人",
    "confirm": "确认缺陷",
    "start": "开始处理",
    "fix": "标记已修复",
    "retest": "提交待复测",
    "close": "关闭缺陷",
    "reopen": "重新打开缺陷",
    "reject": "拒绝缺陷",
}


def to_defect_out(defect: Defect) -> DefectOut:
    """将 Defect ORM 转换为响应模型并附带当前合法的下一状态列表。"""
    out = DefectOut.model_validate(defect)
    out.allowed_next_statuses = get_allowed_next_statuses(defect.status)
    return out


def next_defect_key(db: Session, project_id: int) -> str:
    """生成项目内唯一递增缺陷编号（避免软删除/重命名导致编号冲突）。"""
    project = db.get(Project, project_id)
    prefix = project.key if project else f"P{project_id}"
    keys = db.scalars(select(Defect.defect_key).where(Defect.project_id == project_id)).all()
    max_seq = 0
    pattern = re.compile(rf"^{re.escape(prefix)}-BUG-(\d+)$")
    for key in keys:
        match = pattern.match(key or "")
        if match:
            max_seq = max(max_seq, int(match.group(1)))
    return f"{prefix}-BUG-{max_seq + 1:04d}"


def _apply_transition_changes(
    defect: Defect, body: DefectTransitionRequest
) -> tuple[str, dict[str, dict[str, object]]]:
    """校验并应用状态流转及附加字段变更，返回原状态与变更字典。"""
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

    return old_status, changes


def _build_transition_note(
    action: str, old_status: str, new_status: str, changes: dict[str, dict[str, object]], comment: str
) -> str:
    """构建状态流转系统事件说明文本。"""
    note = f"执行动作「{_ACTION_LABELS[action]}」"
    if "status" in changes:
        note += f"：{old_status} -> {new_status}"
    if comment.strip():
        note += f"；备注：{comment.strip()}"
    return note


class DefectLifecycleMixin:
    """缺陷状态机流转、批量更新与批量软删除/恢复能力集合。"""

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

        old_status, changes = _apply_transition_changes(defect, body)
        note = _build_transition_note(body.action, old_status, defect.status, changes, body.comment)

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
                content=(
                    f"{auth.username} 对缺陷「{defect.title}」执行了「{_ACTION_LABELS[body.action]}」"
                    f"（{old_status} -> {defect.status}）。"
                ),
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

        if body.status is not None:
            for defect in rows:
                validate_status_transition(defect.status, body.status)

        changed_status_items: list[tuple[int, str, str, str]] = []
        for defect in rows:
            changes: dict[str, dict[str, object]] = {}
            for field_name in ("module_name", "category", "severity", "priority", "assignee_user_id", "status"):
                val = getattr(body, field_name)
                if val is not None and getattr(defect, field_name) != val:
                    changes[field_name] = {"old": getattr(defect, field_name), "new": val}
                    if field_name == "status":
                        changed_status_items.append((defect.id, defect.defect_key, defect.status, val))
                    setattr(defect, field_name, val)
            if changes:
                msg = f"批量修改字段：{', '.join(sorted(changes.keys()))}"
                if body.comment.strip():
                    msg += f"；备注：{body.comment.strip()}"
                db.add(
                    DefectComment(
                        defect_id=defect.id,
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
        for defect in rows:
            if restore and defect.deleted_at is not None:
                defect.deleted_at = None
                defect.deleted_by = None
                defect.delete_source = ""
                defect.delete_reason = ""
                RecycleBinService.mark_restored_by_resource(
                    db,
                    project_id=project_id,
                    resource_type="defect",
                    resource_id=defect.id,
                    restored_by=auth.user_id,
                )
                affected += 1
            elif not restore and defect.deleted_at is None:
                defect.deleted_at = now
                defect.deleted_by = auth.user_id
                defect.delete_source = source
                defect.delete_reason = reason
                RecycleBinService.record_soft_delete(
                    db,
                    organization_id=org_id,
                    project_id=project_id,
                    resource_type="defect",
                    resource_id=defect.id,
                    resource_key=defect.defect_key,
                    resource_name=defect.title,
                    deleted_by=auth.user_id,
                    deleted_by_name=auth.username,
                    delete_source=source,
                    delete_reason=reason,
                    snapshot_json={
                        "defect_key": defect.defect_key,
                        "status": defect.status,
                        "severity": defect.severity,
                        "priority": defect.priority,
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
            renamed_key = next_defect_key(db, project_id)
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
