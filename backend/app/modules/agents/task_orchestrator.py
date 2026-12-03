"""SuperAgent 协作任务编排总控门面（创建、规划确认、动态修订、Supervisor 对话与调度控制）。

底层并发 DAG 波次调度委托 dag_scheduler.py，状态控制与恢复委托 task_control_service.py。
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role, resolve_project_context
from app.core.errors import AppError
from app.modules.agents.chat_actions import confirm_chat_proposal
from app.modules.agents.context_resolver import resolve_page_context
from app.modules.agents.dag_scheduler import launch_dag_scheduler, wait_all_tasks_idle
from app.modules.agents.event_store import emit_event
from app.modules.agents.intent_router import dispatch_auto_task, find_idempotent_task, resume_clarified_task
from app.modules.agents.plan_validator import validate_plan_revision
from app.modules.agents.role_runtime import RoleStream
from app.modules.agents.supervisor_service import run_supervisor_turn
from app.modules.agents.task_control_service import (
    _load_task_checked,
    cancel_task_state,
    control_worker_state,
    materialize_plan_workers,
    pause_task_state,
    recover_interrupted_tasks_state,
    resume_task_state,
    submit_human_request_state,
)
from app.modules.agents.task_planner import generate_structured_plan
from app.modules.agents.task_setup import create_plan_revision as _create_plan_revision
from app.modules.agents.task_setup import setup_task_and_session as _setup_task_and_session
from app.modules.agents.workspace_models import (
    SuperAgentArtifact,
    SuperAgentHumanRequest,
    SuperAgentPlanRevision,
    SuperAgentTask,
    SuperAgentWorkerRun,
)
from app.modules.execution.models import Job


class TaskOrchestrator:
    """SuperAgent 协作任务创建、规划确认、动态修订、并发调度与人工协同总控服务。"""

    wait_all_idle = staticmethod(wait_all_tasks_idle)

    @staticmethod
    def create_task(
        db: Session,
        auth: AuthContext,
        project_id: int,
        body: dict[str, Any],
        *,
        validated_route: Any | None = None,
    ) -> dict[str, Any]:
        mode = str(body.get("mode") or "execute")
        # F0: 严格先完成组织/项目/角色鉴权与上下文校验，再查询或重放幂等记录
        resolve_project_context(db, auth, project_id, min_role="viewer" if mode in {"direct", "auto"} else "tester")
        if body.get("page_context"):
            resolve_page_context(db, auth, project_id, body.get("page_context"))
        reused = find_idempotent_task(
            db,
            project_id,
            body.get("idempotency_key"),
            actor_user_id=auth.user_id,
            operation="superagent.task.create",
            payload=body,
        )
        if reused:
            return reused
        task, parent_job, page_ctx, eff_role = _setup_task_and_session(db, auth, project_id, body)
        if task.mode == "auto":
            return dispatch_auto_task(
                db, auth, task, parent_job, page_ctx, eff_role, validated_route=validated_route
            )
        if task.mode == "direct":
            reply = run_supervisor_turn(db, auth, task, page_ctx, task.goal)
            task.phase, task.status, task.status_reason = "completed", "succeeded", "Supervisor 直聊完成"
            parent_job.phase, parent_job.status, parent_job.progress, parent_job.finished_at = "completed", "succeeded", 100, datetime.now(UTC)
            emit_event(
                db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=parent_job.id,
                event_family="session.message.completed", payload={"session_id": task.session_id, "message_id": reply["message_id"], "role": "assistant", "content": reply["reply"]},
            )
            emit_event(
                db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=parent_job.id,
                event_family="task.completed", payload={"task_id": task.id, "phase": "completed", "completed_nodes": 0, "total_nodes": 0},
            )
            db.commit()
            return {"task": task, "supervisor_reply": reply, "plan": None}

        plan, planning = generate_structured_plan(
            db, auth, task, goal=task.goal, user_role=eff_role,
            custom_nodes=body.get("nodes"), custom_edges=body.get("edges"),
        )
        task.effective_team_snapshot_json = {**task.effective_team_snapshot_json, "planning": planning}
        if task.mode == "plan_first" or any(node.requires_confirmation for node in plan.nodes):
            plan_rev = _create_plan_revision(db, task=task, plan=plan, status="draft", created_by_role="planner")
            req = SuperAgentHumanRequest(
                project_id=project_id, task_id=task.id, request_type="plan_confirm",
                title=f"请确认执行计划 v{plan_rev.version_no}：{task.title}",
                prompt="请审阅拆解后的执行节点、依赖关系与预算上限，确认后开始并发执行。",
                payload_json={"plan_version": plan_rev.version_no, "nodes": plan_rev.nodes_json, "edges": plan_rev.edges_json},
                bound_revision=plan_rev.version_no, risk_level="low", status="pending", requested_by_worker="planner",
            )
            db.add(req)
            db.flush()
            task.phase, task.status, task.status_reason = "waiting_input", "waiting_approval", "等待人工确认执行计划 v1"
            parent_job.phase, parent_job.status = "waiting_input", "waiting_approval"
            emit_event(db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=parent_job.id, event_family="task.plan.generated", payload={"task_id": task.id, "plan_version": plan_rev.version_no, "node_count": len(plan.nodes)})
            emit_event(db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=parent_job.id, event_family="human.input.required", payload={"request_id": req.id, "request_type": "plan_confirm", "title": req.title})
            db.commit()
            return {"task": task, "plan": plan_rev, "human_request_id": req.id}

        plan_rev = _create_plan_revision(db, task=task, plan=plan, status="confirmed", created_by_role="planner", confirmed_by=auth.user_id)
        materialize_plan_workers(db, task=task, plan_rev=plan_rev, plan=plan, user_id=auth.user_id)
        task.phase, task.status, task.status_reason = "running", "running", "计划已确认，后台并发调度启动"
        parent_job.phase, parent_job.status = "running", "running"
        emit_event(db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=parent_job.id, event_family="task.plan.generated", payload={"task_id": task.id, "plan_version": plan_rev.version_no, "node_count": len(plan.nodes)})
        emit_event(db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=parent_job.id, event_family="task.started", payload={"task_id": task.id, "plan_version": plan_rev.version_no, "phase": "running", "total_nodes": len(plan.nodes)})
        db.commit()
        launch_dag_scheduler(task.id, auth)
        return {"task": task, "plan": plan_rev}

    @staticmethod
    def list_tasks(
        db: Session, auth: AuthContext, project_id: int, *, phase: str | None = None, limit: int = 50, execution_only: bool = False
    ) -> list[SuperAgentTask]:
        _, role = require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(SuperAgentTask).where(SuperAgentTask.project_id == project_id)
        if role != "owner" and not auth.is_admin:
            stmt = stmt.where(SuperAgentTask.created_by == auth.user_id)
        if phase:
            stmt = stmt.where(SuperAgentTask.phase == phase)
        if execution_only:
            stmt = stmt.where(SuperAgentTask.mode != "direct", SuperAgentTask.current_plan_version > 0)
        return list(db.scalars(stmt.order_by(SuperAgentTask.id.desc()).limit(min(max(limit, 1), 200))).all())

    @staticmethod
    def get_task_detail(db: Session, auth: AuthContext, project_id: int, task_id: int) -> dict[str, Any]:
        task = _load_task_checked(db, auth, project_id, task_id, min_role="viewer")
        plans = list(db.scalars(select(SuperAgentPlanRevision).where(SuperAgentPlanRevision.task_id == task.id).order_by(SuperAgentPlanRevision.version_no.desc())).all())
        workers = list(db.scalars(select(SuperAgentWorkerRun).where(SuperAgentWorkerRun.task_id == task.id).order_by(SuperAgentWorkerRun.id.asc())).all())
        reqs = list(db.scalars(select(SuperAgentHumanRequest).where(SuperAgentHumanRequest.task_id == task.id).order_by(SuperAgentHumanRequest.id.desc())).all())
        artifacts = list(db.scalars(select(SuperAgentArtifact).where(SuperAgentArtifact.task_id == task.id).order_by(SuperAgentArtifact.id.desc())).all())
        return {"task": task, "plans": plans, "workers": workers, "human_requests": reqs, "artifacts": artifacts}

    @staticmethod
    def chat_with_supervisor(
        db: Session, auth: AuthContext, project_id: int, task_id: int, *, message: str, page_context: dict[str, Any] | None = None, stream: RoleStream | None = None, record_user: bool = True,
    ) -> dict[str, Any]:
        """后台 Worker 运行期间始终保持非阻塞可对话：汇报真实进度或补充上下文。"""
        task = _load_task_checked(db, auth, project_id, task_id, min_role="viewer")
        selected = resolve_page_context(db, auth, project_id, page_context) if page_context else task.page_context_json or {}
        if task.phase == "waiting_input" and (task.clarification_state_json or {}).get("pending"):
            resumed = resume_clarified_task(db, auth, task, message, page_context=selected, record_user=record_user)
            reply = resumed["supervisor_reply"]
            return {"task_id": task.id, "session_id": task.session_id, "task_phase": task.phase, **reply}
        workers = db.scalars(select(SuperAgentWorkerRun).where(
            SuperAgentWorkerRun.task_id == task.id, SuperAgentWorkerRun.plan_version == task.current_plan_version,
        )).all()
        snapshot = {
            "task_id": task.id, "title": task.title, "plan_version": task.current_plan_version,
            "task_version": task.version, "phase": task.phase, "status": task.status,
            "workers": [{"id": row.id, "node_key": row.node_key, "title": row.title, "phase": row.phase} for row in workers],
        }
        reply = run_supervisor_turn(db, auth, task, selected, message, snapshot=snapshot, stream=stream, record_user=record_user)
        emit_event(
            db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id,
            event_family="session.message.completed",
            payload={"session_id": task.session_id, "role": "assistant", "content": reply["reply"], **reply},
        )
        db.commit()
        return {"task_id": task.id, "session_id": task.session_id, "task_phase": task.phase, **reply}

    @staticmethod
    def confirm_chat_action(db: Session, auth: AuthContext, project_id: int, task_id: int, message_id: int) -> dict[str, Any]:
        return confirm_chat_proposal(db, auth, project_id, task_id, message_id)

    @staticmethod
    def confirm_plan(
        db: Session, auth: AuthContext, project_id: int, task_id: int, *, plan_version: int | None = None, edited_nodes: list[dict[str, Any]] | None = None, edited_edges: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        task = _load_task_checked(db, auth, project_id, task_id, min_role="tester")
        db.refresh(task, with_for_update={"key_share": True})
        _, role = require_project_role(db, auth, project_id, min_role="tester")
        target_ver = plan_version or task.current_plan_version
        plan_rev = db.scalar(select(SuperAgentPlanRevision).where(SuperAgentPlanRevision.task_id == task.id, SuperAgentPlanRevision.version_no == target_ver))
        if plan_rev is None:
            raise AppError(404, "PLAN_NOT_FOUND", f"未找到计划版本 v{target_ver}")
        if target_ver != task.current_plan_version:
            raise AppError(409, "PLAN_VERSION_CONFLICT", "计划版本已变化，请刷新后重新确认")
        if plan_rev.status == "confirmed" and edited_nodes is None:
            return {"task": task, "plan": plan_rev}
        if plan_rev.status != "draft" or task.status != "waiting_approval":
            raise AppError(409, "PLAN_NOT_CONFIRMABLE", "当前任务没有可确认的计划")
        if edited_nodes is not None:
            plan, _ = generate_structured_plan(db, auth, task, goal=plan_rev.goal, user_role=role, custom_nodes=edited_nodes, custom_edges=edited_edges)
            plan_rev.status = "superseded"
            plan_rev = _create_plan_revision(db, task=task, plan=plan, status="confirmed", created_by_role="human", confirmed_by=auth.user_id)
        else:
            plan, _ = generate_structured_plan(
                db, auth, task, goal=plan_rev.goal, user_role=role,
                custom_nodes=plan_rev.nodes_json, custom_edges=plan_rev.edges_json,
            )
            plan_rev.status, plan_rev.confirmed_by, plan_rev.confirmed_at = "confirmed", auth.user_id, datetime.now(UTC)

        for req in db.scalars(select(SuperAgentHumanRequest).where(SuperAgentHumanRequest.task_id == task.id, SuperAgentHumanRequest.request_type == "plan_confirm", SuperAgentHumanRequest.status == "pending")).all():
            req.status, req.decided_by, req.decided_at = "approved", auth.user_id, datetime.now(UTC)

        materialize_plan_workers(db, task=task, plan_rev=plan_rev, plan=plan, user_id=auth.user_id)
        task.phase, task.status, task.status_reason = "running", "running", f"计划 v{plan_rev.version_no} 已确认并启动调度"
        if task.parent_job_id:
            pj = db.get(Job, task.parent_job_id)
            if pj:
                pj.phase, pj.status = "running", "running"
        emit_event(db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id, event_family="task.started", payload={"task_id": task.id, "plan_version": plan_rev.version_no, "phase": "running", "total_nodes": len(plan.nodes)})
        db.commit()
        launch_dag_scheduler(task.id, auth)
        return {"task": task, "plan": plan_rev}

    @staticmethod
    def revise_plan(
        db: Session, auth: AuthContext, project_id: int, task_id: int, *, goal: str | None = None, nodes: list[dict[str, Any]], edges: list[dict[str, Any]] | None = None, expected_version: int | None = None
    ) -> dict[str, Any]:
        """生成 v+1 修订计划：校验已开始/已完成节点不可原地篡改，并仅更新/新增未启动节点。"""
        task = _load_task_checked(db, auth, project_id, task_id, min_role="tester")
        db.refresh(task, with_for_update={"key_share": True})
        _, role = require_project_role(db, auth, project_id, min_role="tester")
        if expected_version is not None and expected_version != task.current_plan_version:
            raise AppError(409, "PLAN_VERSION_CONFLICT", "计划修订基于过期版本，请先刷新")
        new_plan, _ = generate_structured_plan(
            db, auth, task, goal=goal or task.goal, user_role=role, custom_nodes=nodes, custom_edges=edges,
        )
        existing_workers = list(db.scalars(select(SuperAgentWorkerRun).where(SuperAgentWorkerRun.task_id == task.id, SuperAgentWorkerRun.plan_version == task.current_plan_version)).all())
        rev_check = validate_plan_revision(existing_workers, new_plan)
        if not rev_check["valid"]:
            raise AppError(409, "PLAN_REVISION_INVALID", f"修订计划被拒绝：{'；'.join(rev_check['errors'])}")

        old_rev = db.scalar(select(SuperAgentPlanRevision).where(SuperAgentPlanRevision.task_id == task.id, SuperAgentPlanRevision.version_no == task.current_plan_version))
        if old_rev is not None:
            old_rev.status = "superseded"
        new_rev = _create_plan_revision(db, task=task, plan=new_plan, status="confirmed", created_by_role="human", confirmed_by=auth.user_id)
        materialize_plan_workers(db, task=task, plan_rev=new_rev, plan=new_plan, user_id=auth.user_id, previous_version=old_rev.version_no if old_rev else None)
        if task.phase in {"completed", "partially_failed", "waiting_input"}:
            task.phase, task.status = "running", "running"
            if task.parent_job_id and (parent_job := db.get(Job, task.parent_job_id)):
                parent_job.phase, parent_job.status = "running", "running"
        task.version += 1
        emit_event(db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id, event_family="task.plan.updated", payload={"task_id": task.id, "plan_version": new_rev.version_no, **rev_check})
        db.commit()
        if task.phase == "running":
            launch_dag_scheduler(task.id, auth)
        return {"task": task, "plan": new_rev, "revision_impact": rev_check}

    @staticmethod
    def pause_task(db: Session, auth: AuthContext, project_id: int, task_id: int) -> SuperAgentTask:
        return pause_task_state(db, auth, project_id, task_id)

    @staticmethod
    def resume_task(db: Session, auth: AuthContext, project_id: int, task_id: int) -> SuperAgentTask:
        task, should_sched = resume_task_state(db, auth, project_id, task_id)
        if should_sched:
            launch_dag_scheduler(task.id, auth)
        return task

    @staticmethod
    def cancel_task(db: Session, auth: AuthContext, project_id: int, task_id: int) -> SuperAgentTask:
        return cancel_task_state(db, auth, project_id, task_id)

    @staticmethod
    def control_worker(db: Session, auth: AuthContext, project_id: int, task_id: int, worker_id: int, *, action: str) -> SuperAgentWorkerRun:
        worker, should_sched = control_worker_state(db, auth, project_id, task_id, worker_id, action=action)
        if should_sched:
            launch_dag_scheduler(task_id, auth)
        return worker

    @staticmethod
    def list_inbox(
        db: Session, auth: AuthContext, project_id: int, *, task_id: int | None = None, status: str | None = None, request_type: str | None = None
    ) -> list[SuperAgentHumanRequest]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(SuperAgentHumanRequest).where(SuperAgentHumanRequest.project_id == project_id)
        if task_id is not None:
            stmt = stmt.where(SuperAgentHumanRequest.task_id == task_id)
        if status:
            stmt = stmt.where(SuperAgentHumanRequest.status == status)
        if request_type:
            stmt = stmt.where(SuperAgentHumanRequest.request_type == request_type)
        return list(db.scalars(stmt.order_by(SuperAgentHumanRequest.id.desc()).limit(200)).all())

    @staticmethod
    def submit_human_request(
        db: Session, auth: AuthContext, project_id: int, request_id: int, *, decision: str, response_json: dict[str, Any] | None = None, comment: str = ""
    ) -> SuperAgentHumanRequest:
        res = submit_human_request_state(db, auth, project_id, request_id, decision=decision, response_json=response_json, comment=comment)
        if res.get("trigger_confirm_plan"):
            TaskOrchestrator.confirm_plan(db, auth, project_id, res["task_id"], edited_nodes=res.get("edited_nodes"))
        elif res.get("should_schedule"):
            launch_dag_scheduler(res["task_id"], auth)
        return res["request"]

    @staticmethod
    def recover_interrupted_tasks(db: Session, auth: AuthContext, project_id: int, *, task_id: int | None = None) -> dict[str, Any]:
        res = recover_interrupted_tasks_state(db, auth, project_id, task_id=task_id)
        for tid in res.get("tasks_to_schedule", []):
            launch_dag_scheduler(tid, auth)
        return res
