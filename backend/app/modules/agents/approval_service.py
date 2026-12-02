"""人工审批与任务恢复服务（基于 Pydantic AI Deferred Tools 原生机制）。

安全不变量：
- 审批单绑定 project_id、session_id、tool_call_id、tool_name、actual_args 快照、args_hash 与 expires_at；
- 支持批准、拒绝、重新申请、过期检测与原生会话恢复（DeferredToolResults）；
- 审批执行前必须重新校验后端 RBAC 权限与参数哈希一致性；
- 严禁重复执行已消费审批（consumed_at / status != 'pending'），严禁通过修改参数绕过原审批范围。
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic_ai import DeferredToolResults, ToolApproved, ToolDenied
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import PROJECT_ROLE_RANK, AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.agents.event_store import emit_event
from app.modules.agents.model_center import ModelCenterService
from app.modules.agents.models import AgentApproval, AgentConfig, AgentSession
from app.modules.agents.runtime import run_agent_turn
from app.modules.agents.tool_registry import PLATFORM_TOOLS, compute_args_hash, execute_platform_tool
from app.modules.agents.workspace_models import SuperAgentHumanRequest
from app.modules.system.service import record_audit


class ApprovalService:
    """有副作用工具的人工审批与会话恢复服务。"""

    @staticmethod
    def list_approvals(
        db: Session, auth: AuthContext, project_id: int, *, session_id: int | None = None
    ) -> list[AgentApproval]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(AgentApproval).where(AgentApproval.project_id == project_id)
        if session_id is not None:
            stmt = stmt.where(AgentApproval.session_id == session_id)
        rows = list(db.scalars(stmt.order_by(AgentApproval.id.desc()).limit(100)).all())
        now = datetime.now(UTC)
        dirty = False
        for ap in rows:
            if ap.status == "pending" and ap.expires_at <= now:
                ap.status = "expired"
                dirty = True
        if dirty:
            db.commit()
        return rows

    @staticmethod
    def reapply_approval(
        db: Session,
        auth: AuthContext,
        project_id: int,
        approval_id: int,
        *,
        actual_args: dict[str, Any] | None = None,
        expires_minutes: int = 30,
    ) -> AgentApproval:
        """对已过期或被拒绝的审批重新发起申请（原记录置为 superseded，生成新哈希与有效期）。"""
        require_project_role(db, auth, project_id, min_role="tester")
        old = db.scalar(
            select(AgentApproval).where(AgentApproval.id == approval_id, AgentApproval.project_id == project_id)
        )
        if old is None:
            raise AppError(404, "APPROVAL_NOT_FOUND", "审批记录不存在")
        if old.status == "executed":
            raise AppError(409, "APPROVAL_ALREADY_CONSUMED", "已执行完成的审批不可重新申请，请发起新的操作")
        args = actual_args if actual_args is not None else dict(old.actual_args or {})
        new_hash = compute_args_hash(old.tool_name, args)
        if old.status == "pending":
            old.status = "superseded"
        new_ap = AgentApproval(
            project_id=project_id,
            session_id=old.session_id,
            requested_by=auth.user_id,
            tool_call_id=old.tool_call_id,
            tool_name=old.tool_name,
            operation_summary=old.operation_summary,
            actual_args=args,
            args_hash=new_hash,
            status="pending",
            expires_at=datetime.now(UTC) + timedelta(minutes=expires_minutes),
        )
        db.add(new_ap)
        db.commit()
        db.refresh(new_ap)
        return new_ap

    @staticmethod
    def _validate_pending_approval(
        db: Session,
        auth: AuthContext,
        project_id: int,
        approval_id: int,
        *,
        override_args: dict[str, Any] | None,
    ) -> tuple[AgentApproval, int, str]:
        """校验审批状态、有效期、未消费标记、参数哈希一致性与执行人权限（行锁防并发重放）。"""
        org_id, role = require_project_role(db, auth, project_id, min_role="tester")
        ap = db.scalar(
            select(AgentApproval)
            .where(AgentApproval.id == approval_id, AgentApproval.project_id == project_id)
            .with_for_update()
        )
        if ap is None:
            raise AppError(404, "APPROVAL_NOT_FOUND", "审批记录不存在")
        if ap.consumed_at is not None or ap.status != "pending":
            raise AppError(409, "APPROVAL_ALREADY_CONSUMED", f"审批已处理或已消费（当前状态：{ap.status}），禁止重复执行")
        if ap.expires_at <= datetime.now(UTC):
            ap.status = "expired"
            db.commit()
            raise AppError(410, "APPROVAL_EXPIRED", "审批已过期，请重新申请")

        # 校验落库快照本身未被篡改且 override_args 与原哈希完全一致
        stored_hash = compute_args_hash(ap.tool_name, ap.actual_args or {})
        if stored_hash != ap.args_hash:
            raise AppError(409, "APPROVAL_ARGS_MODIFIED", "审批参数快照哈希校验失败，禁止执行")
        if override_args is not None:
            new_hash = compute_args_hash(ap.tool_name, override_args)
            if new_hash != ap.args_hash:
                raise AppError(409, "APPROVAL_ARGS_MODIFIED", "审批参数已发生变化，必须重新发起人工确认")

        spec = PLATFORM_TOOLS.get(ap.tool_name)
        if spec is None:
            raise AppError(400, "TOOL_NOT_FOUND", f"工具 {ap.tool_name} 不存在")
        if PROJECT_ROLE_RANK.get(role, 0) < PROJECT_ROLE_RANK.get(spec.permission, 99):
            raise AppError(403, "APPROVAL_PERMISSION_DENIED", f"当前角色 ({role}) 无权批准执行工具 {ap.tool_name}")

        return ap, org_id, role

    @staticmethod
    def _sync_post_decision(db: Session, ap: AgentApproval, *, approve: bool, auth: AuthContext) -> None:
        """同步恢复会话活跃态、更新关联 Inbox 事项并推送审批事件。"""
        other_pending = db.scalar(
            select(AgentApproval.id).where(
                AgentApproval.session_id == ap.session_id,
                AgentApproval.status == "pending",
                AgentApproval.id != ap.id,
            )
        )
        if other_pending is None:
            sess = db.get(AgentSession, ap.session_id)
            if sess is not None and sess.status == "waiting_approval":
                sess.status = "active"

        linked_req = db.scalar(
            select(SuperAgentHumanRequest).where(
                SuperAgentHumanRequest.approval_id == ap.id,
                SuperAgentHumanRequest.status == "pending",
            )
        )
        if linked_req is not None:
            linked_req.status = "approved" if approve else "rejected"
            linked_req.decided_by = auth.user_id
            linked_req.decided_at = ap.decided_at
            linked_req.response_json = {"approve": approve, "decision_note": ap.decision_note}

        if ap.task_id is not None:
            emit_event(
                db,
                project_id=ap.project_id,
                task_id=ap.task_id,
                session_id=ap.session_id,
                worker_run_id=ap.worker_run_id,
                job_id=ap.job_id,
                event_family="approval.approved" if approve else "approval.rejected",
                payload={
                    "approval_id": ap.id,
                    "request_id": linked_req.id if linked_req else None,
                    "tool_name": ap.tool_name,
                    "target_env": ap.target_env,
                    "risk_level": ap.risk_level,
                    "scope_version": ap.scope_version,
                    "impact_summary": ap.impact_summary,
                },
            )

    @staticmethod
    def decide_and_execute_approval(
        db: Session,
        auth: AuthContext,
        project_id: int,
        approval_id: int,
        *,
        approve: bool,
        override_args: dict[str, Any] | None = None,
        decision_note: str = "",
    ) -> AgentApproval:
        """同步批准并执行单个工具（或拒绝），严格防重放与防参数篡改，并同步更新会话状态。"""
        ap, org_id, _ = ApprovalService._validate_pending_approval(
            db, auth, project_id, approval_id, override_args=override_args
        )
        now = datetime.now(UTC)
        ap.decided_by = auth.user_id
        ap.decided_at = now
        ap.decision_note = decision_note
        ap.consumed_at = now

        if not approve:
            ap.status = "rejected"
            ApprovalService._sync_post_decision(db, ap, approve=False, auth=auth)
            db.commit()
            db.refresh(ap)
            return ap

        exec_res = execute_platform_tool(
            db,
            auth,
            project_id,
            ap.tool_name,
            ap.actual_args or {},
            session_id=ap.session_id,
            approval_id=ap.id,
        )
        ap.status = "executed"
        ap.execution_result = exec_res
        ApprovalService._sync_post_decision(db, ap, approve=True, auth=auth)
        record_audit(
            db,
            action="agent.approval.execute",
            resource_type="agent_approval",
            resource_id=ap.id,
            summary=f"人工审批并执行工具：{ap.tool_name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(ap)
        return ap

    @staticmethod
    def _load_session_and_agent(db: Session, project_id: int, session_id: int | None) -> tuple[AgentSession, AgentConfig]:
        session = db.scalar(select(AgentSession).where(AgentSession.id == session_id, AgentSession.project_id == project_id))
        if session is None:
            raise AppError(404, "SESSION_NOT_FOUND", "关联会话不存在")
        agent_cfg = db.get(AgentConfig, session.agent_id) if session.agent_id else None
        if agent_cfg is None:
            raise AppError(404, "AGENT_NOT_FOUND", "关联 Agent 配置不存在")
        return session, agent_cfg

    @staticmethod
    def _collect_deferred_batch(db: Session, current: AgentApproval, *, approve: bool) -> tuple[list[AgentApproval], int]:
        """检查同会话是否存在多延迟工具调用批次，未决策完毕则等待齐备后再统一恢复。"""
        other_pending = list(
            db.scalars(
                select(AgentApproval).where(
                    AgentApproval.session_id == current.session_id,
                    AgentApproval.status == "pending",
                    AgentApproval.tool_call_id != "",
                    AgentApproval.id != current.id,
                )
            ).all()
        )
        current.status = "approved" if approve else "rejected"
        if other_pending:
            return [current], len(other_pending)

        prior_decided = list(
            db.scalars(
                select(AgentApproval).where(
                    AgentApproval.session_id == current.session_id,
                    AgentApproval.tool_call_id != "",
                    AgentApproval.status.in_(["approved", "rejected"]),
                    AgentApproval.execution_result.is_(None),
                    AgentApproval.id != current.id,
                )
            ).all()
        )
        return [*prior_decided, current], 0

    @staticmethod
    def _finalize_resumed_batch(
        db: Session,
        batch: list[AgentApproval],
        resumed: dict[str, Any],
        auth: AuthContext,
    ) -> None:
        for item in batch:
            if item.status == "approved":
                item.status = "executed"
                matched = next(
                    (ev.get("result") for ev in resumed.get("tool_events", []) if ev.get("tool") == item.tool_name),
                    None,
                )
                item.execution_result = matched or {"resumed": True}
            else:
                item.execution_result = {"denied": True, "reason": item.decision_note or "人工审批拒绝"}
            ApprovalService._sync_post_decision(db, item, approve=(item.status == "executed"), auth=auth)

    @staticmethod
    async def decide_and_resume_session(
        db: Session,
        auth: AuthContext,
        project_id: int,
        approval_id: int,
        *,
        approve: bool,
        override_args: dict[str, Any] | None = None,
        decision_note: str = "",
    ) -> dict[str, Any]:
        """使用 Pydantic AI 原生 DeferredToolResults 批准/拒绝审批并支持多延迟工具批次恢复。"""
        ap, org_id, role = ApprovalService._validate_pending_approval(
            db, auth, project_id, approval_id, override_args=override_args
        )
        session, agent_cfg = ApprovalService._load_session_and_agent(db, project_id, ap.session_id)
        now = datetime.now(UTC)
        ap.decided_by, ap.decided_at, ap.decision_note, ap.consumed_at = auth.user_id, now, decision_note, now

        if not ap.tool_call_id or not session.pydantic_messages_json:
            ap.status, ap.consumed_at = "pending", None
            db.flush()
            updated = ApprovalService.decide_and_execute_approval(
                db, auth, project_id, approval_id, approve=approve, override_args=override_args, decision_note=decision_note
            )
            return {"approval": updated, "resumed_turn": None}

        batch, remaining = ApprovalService._collect_deferred_batch(db, ap, approve=approve)
        if remaining > 0:
            db.commit()
            db.refresh(ap)
            return {"approval": ap, "resumed_turn": None, "remaining_pending": remaining}

        approvals_map = {
            item.tool_call_id: ToolApproved()
            if item.status == "approved"
            else ToolDenied(message=item.decision_note or "人工审批已拒绝执行该有副作用操作。")
            for item in batch
            if item.tool_call_id
        }
        model_chain = ModelCenterService.resolve_model_chain(db, org_id, agent_default_model_id=agent_cfg.default_model_id)
        resumed = await run_agent_turn(
            db, auth=auth, organization_id=org_id, project_id=project_id, user_project_role=role,
            session=session, agent_cfg=agent_cfg, model_chain=model_chain, user_message=None,
            deferred_tool_results=DeferredToolResults(approvals=approvals_map),
        )
        ApprovalService._finalize_resumed_batch(db, batch, resumed, auth)
        record_audit(
            db, action="agent.approval.resume", resource_type="agent_approval", resource_id=ap.id,
            summary=f"人工审批并恢复会话：{ap.tool_name} ({'批准' if approve else '拒绝'}，批次={len(batch)})",
            actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
        )
        db.commit()
        db.refresh(ap)
        return {"approval": ap, "resumed_turn": resumed}
