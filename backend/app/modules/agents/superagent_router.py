"""SuperAgent 协作任务、版本化 DAG 计划、Worker 控制、持久化 SSE 事件流与人工 Inbox REST 子路由。"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.agents.artifact_router import artifact_router
from app.modules.agents.conversation_router import conversation_router
from app.modules.agents.event_store import (
    list_task_events,
    serialize_event_envelope,
    stream_task_events_sse,
)
from app.modules.agents.supervisor_stream import stream_supervisor
from app.modules.agents.task_control_service import _load_task_checked
from app.modules.agents.task_orchestrator import TaskOrchestrator
from app.modules.agents.team_router import team_router
from app.modules.agents.workspace_schemas import (
    HumanRequestOut,
    HumanRequestRespond,
    PlanConfirmRequest,
    PlanReviseRequest,
    PlanRevisionOut,
    SuperAgentArtifactOut,
    SuperAgentTaskCreate,
    SuperAgentTaskOut,
    TaskChatRequest,
    WorkerRunOut,
)

superagent_router = APIRouter()
superagent_router.include_router(team_router)
superagent_router.include_router(artifact_router)
superagent_router.include_router(conversation_router)


@superagent_router.get("/projects/{project_id}/superagent/tasks", response_model=list[SuperAgentTaskOut])
def list_tasks(
    project_id: int,
    phase: str | None = Query(default=None),
    execution_only: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[SuperAgentTaskOut]:
    rows = TaskOrchestrator.list_tasks(db, auth, project_id, phase=phase, limit=limit, execution_only=execution_only)
    return [SuperAgentTaskOut.model_validate(t) for t in rows]


@superagent_router.post("/projects/{project_id}/superagent/tasks", status_code=status.HTTP_201_CREATED)
def create_task(
    project_id: int,
    body: SuperAgentTaskCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    res = TaskOrchestrator.create_task(db, auth, project_id, body.model_dump())
    out: dict[str, Any] = {
        "task": SuperAgentTaskOut.model_validate(res["task"]).model_dump(mode="json"),
        "plan": PlanRevisionOut.model_validate(res["plan"]).model_dump(mode="json") if res.get("plan") else None,
    }
    if "supervisor_reply" in res:
        out["supervisor_reply"] = res["supervisor_reply"]
    if "human_request_id" in res:
        out["human_request_id"] = res["human_request_id"]
    return out


@superagent_router.get("/projects/{project_id}/superagent/tasks/{task_id}")
def get_task_detail(
    project_id: int,
    task_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    detail = TaskOrchestrator.get_task_detail(db, auth, project_id, task_id)
    return {
        "task": SuperAgentTaskOut.model_validate(detail["task"]).model_dump(mode="json"),
        "plans": [PlanRevisionOut.model_validate(p).model_dump(mode="json") for p in detail["plans"]],
        "workers": [WorkerRunOut.model_validate(w).model_dump(mode="json") for w in detail["workers"]],
        "human_requests": [HumanRequestOut.model_validate(r).model_dump(mode="json") for r in detail["human_requests"]],
        "artifacts": [SuperAgentArtifactOut.model_validate(a).model_dump(mode="json") for a in detail["artifacts"]],
    }


@superagent_router.post("/projects/{project_id}/superagent/tasks/{task_id}/chat")
def chat_with_supervisor(
    project_id: int,
    task_id: int,
    body: TaskChatRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return TaskOrchestrator.chat_with_supervisor(
        db, auth, project_id, task_id, message=body.message, page_context=body.page_context
    )


@superagent_router.post("/projects/{project_id}/superagent/tasks/{task_id}/chat/stream", response_class=StreamingResponse)
def chat_with_supervisor_stream(
    project_id: int, task_id: int, body: TaskChatRequest,
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> StreamingResponse:
    _load_task_checked(db, auth, project_id, task_id, min_role="viewer")
    return StreamingResponse(
        stream_supervisor(auth, project_id, task_id, body.message, body.page_context), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@superagent_router.post("/projects/{project_id}/superagent/tasks/{task_id}/chat/{message_id}/confirm")
def confirm_chat_action(
    project_id: int, task_id: int, message_id: int,
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> dict[str, Any]:
    return TaskOrchestrator.confirm_chat_action(db, auth, project_id, task_id, message_id)


@superagent_router.post("/projects/{project_id}/superagent/tasks/{task_id}/pause", response_model=SuperAgentTaskOut)
def pause_task(
    project_id: int, task_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> SuperAgentTaskOut:
    return SuperAgentTaskOut.model_validate(TaskOrchestrator.pause_task(db, auth, project_id, task_id))


@superagent_router.post("/projects/{project_id}/superagent/tasks/{task_id}/resume", response_model=SuperAgentTaskOut)
def resume_task(
    project_id: int, task_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> SuperAgentTaskOut:
    return SuperAgentTaskOut.model_validate(TaskOrchestrator.resume_task(db, auth, project_id, task_id))


@superagent_router.post("/projects/{project_id}/superagent/tasks/{task_id}/cancel", response_model=SuperAgentTaskOut)
def cancel_task(
    project_id: int, task_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> SuperAgentTaskOut:
    return SuperAgentTaskOut.model_validate(TaskOrchestrator.cancel_task(db, auth, project_id, task_id))


@superagent_router.post("/projects/{project_id}/superagent/tasks/{task_id}/recover")
def recover_single_task(
    project_id: int, task_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return TaskOrchestrator.recover_interrupted_tasks(db, auth, project_id, task_id=task_id)


@superagent_router.post("/projects/{project_id}/superagent/recover")
def recover_project_tasks(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return TaskOrchestrator.recover_interrupted_tasks(db, auth, project_id)


@superagent_router.post("/projects/{project_id}/superagent/tasks/{task_id}/plan/confirm")
def confirm_plan(
    project_id: int,
    task_id: int,
    body: PlanConfirmRequest | None = None,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    res = TaskOrchestrator.confirm_plan(
        db,
        auth,
        project_id,
        task_id,
        plan_version=body.plan_version if body else None,
        edited_nodes=body.nodes if body else None,
        edited_edges=body.edges if body else None,
    )
    return {
        "task": SuperAgentTaskOut.model_validate(res["task"]).model_dump(mode="json"),
        "plan": PlanRevisionOut.model_validate(res["plan"]).model_dump(mode="json"),
    }


@superagent_router.post("/projects/{project_id}/superagent/tasks/{task_id}/plan/revise")
def revise_plan(
    project_id: int,
    task_id: int,
    body: PlanReviseRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    res = TaskOrchestrator.revise_plan(
        db, auth, project_id, task_id, goal=body.goal, nodes=body.nodes, edges=body.edges, expected_version=body.expected_version
    )
    return {
        "task": SuperAgentTaskOut.model_validate(res["task"]).model_dump(mode="json"),
        "plan": PlanRevisionOut.model_validate(res["plan"]).model_dump(mode="json"),
        "revision_impact": res["revision_impact"],
    }


@superagent_router.get("/projects/{project_id}/superagent/tasks/{task_id}/events")
def get_task_events(
    project_id: int,
    task_id: int,
    after_id: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    _load_task_checked(db, auth, project_id, task_id, min_role="viewer")
    rows = list_task_events(db, project_id, task_id, after_id=after_id, limit=limit)
    return [serialize_event_envelope(ev) for ev in rows]


@superagent_router.get("/projects/{project_id}/superagent/tasks/{task_id}/events/stream")
async def stream_task_events(
    project_id: int,
    task_id: int,
    after_id: int = Query(default=0, ge=0),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """持久化游标 SSE 实时事件流（同时支持 after_id 查询参数与 HTTP Last-Event-ID 请求头）。"""
    _load_task_checked(db, auth, project_id, task_id, min_role="viewer")
    header_cursor = int(last_event_id) if (last_event_id and last_event_id.isdigit()) else 0
    cursor = max(after_id, header_cursor)
    return StreamingResponse(
        stream_task_events_sse(project_id, task_id, after_id=cursor),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@superagent_router.post(
    "/projects/{project_id}/superagent/tasks/{task_id}/workers/{worker_id}/{action}",
    response_model=WorkerRunOut,
)
def control_worker(
    project_id: int,
    task_id: int,
    worker_id: int,
    action: Literal["pause", "cancel", "retry"],
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WorkerRunOut:
    worker = TaskOrchestrator.control_worker(db, auth, project_id, task_id, worker_id, action=action)
    return WorkerRunOut.model_validate(worker)


@superagent_router.get("/projects/{project_id}/superagent/inbox", response_model=list[HumanRequestOut])
def list_inbox(
    project_id: int,
    task_id: int | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    request_type: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[HumanRequestOut]:
    rows = TaskOrchestrator.list_inbox(
        db, auth, project_id, task_id=task_id, status=status_filter, request_type=request_type
    )
    return [HumanRequestOut.model_validate(r) for r in rows]


@superagent_router.post(
    "/projects/{project_id}/superagent/inbox/{req_id}/respond",
    response_model=HumanRequestOut,
)
def respond_human_request(
    project_id: int,
    req_id: int,
    body: HumanRequestRespond,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> HumanRequestOut:
    req = TaskOrchestrator.submit_human_request(
        db,
        auth,
        project_id,
        req_id,
        decision=body.decision,
        response_json=body.response_json,
        comment=body.comment,
    )
    return HumanRequestOut.model_validate(req)
