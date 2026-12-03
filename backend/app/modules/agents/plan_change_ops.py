"""F0 版本化复合 DAG 计划变更操作应用器（严禁改写已运行/审批中/评审中/已完成节点）。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.modules.agents.plan_validator import IMMUTABLE_WORKER_PHASES, ROLE_TEMPLATES
from app.modules.agents.workspace_models import SuperAgentPlanRevision, SuperAgentTask, SuperAgentWorkerRun


def _single_proposal_to_op(proposal: dict[str, Any]) -> dict[str, Any]:
    kind = proposal.get("change_kind")
    key = str(proposal.get("target_node_key") or "added_analysis")
    if kind == "update_pending_node":
        return {
            "op": "update_node",
            "node_key": key,
            "title": str(proposal.get("summary") or "")[:200],
            "role_template": proposal.get("candidate_role") or None,
        }
    return {
        "op": "add_node",
        "node_key": key,
        "title": str(proposal.get("summary") or "新增分析")[:80],
        "role_template": proposal.get("candidate_role") or "",
        "depends_on": [],
    }


def _op_add_node(
    op: dict[str, Any], nodes: list[dict[str, Any]], edges: list[dict[str, Any]], nodes_by_key: dict[str, dict[str, Any]]
) -> None:
    key = str(op.get("node_key") or "").strip()
    role = str(op.get("role_template") or "")
    if role not in ROLE_TEMPLATES:
        raise AppError(422, "PLAN_CHANGE_INVALID", f"节点 {key} 的角色模板不可授权")
    if not key or key in nodes_by_key:
        raise AppError(409, "PLAN_CHANGE_CONFLICT", f"目标节点 {key} 已存在或标识无效")
    deps = [str(d) for d in (op.get("depends_on") or []) if str(d).strip()]
    new_node = {
        "node_key": key,
        "title": str(op.get("title") or "新增分析节点")[:200],
        "role_template": role,
        "depends_on": deps,
        "inputs": dict(op.get("inputs") or {}),
    }
    nodes.append(new_node)
    nodes_by_key[key] = new_node
    edges.extend({"source": dep, "target": key, "edge_type": "depends_on"} for dep in deps)


def _op_update_node(
    op: dict[str, Any], edges: list[dict[str, Any]], nodes_by_key: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    key = str(op.get("node_key") or "").strip()
    if key not in nodes_by_key:
        raise AppError(404, "PLAN_NODE_NOT_FOUND", f"待更新节点 {key} 不存在")
    target = nodes_by_key[key]
    if op.get("title"):
        target["title"] = str(op["title"])[:200]
    if op.get("role_template"):
        if op["role_template"] not in ROLE_TEMPLATES:
            raise AppError(422, "PLAN_CHANGE_INVALID", "更新角色模板不可授权")
        target["role_template"] = op["role_template"]
    if op.get("depends_on") is not None:
        deps = [str(d) for d in op["depends_on"] if str(d).strip()]
        target["depends_on"] = deps
        edges = [e for e in edges if e.get("target") != key]
        edges.extend({"source": dep, "target": key, "edge_type": "depends_on"} for dep in deps)
    if isinstance(op.get("inputs"), dict):
        target["inputs"] = {**(target.get("inputs") or {}), **op["inputs"]}
    return edges


def _op_remove_node(
    key: str,
    immutable_keys: set[str],
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    nodes_by_key: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if key not in nodes_by_key:
        raise AppError(404, "PLAN_NODE_NOT_FOUND", f"待移除节点 {key} 不存在")
    dependents = [n["node_key"] for n in nodes if key in (n.get("depends_on") or []) and n["node_key"] != key]
    if any(dep_k in immutable_keys for dep_k in dependents):
        raise AppError(409, "PLAN_CHANGE_CONFLICT", f"节点 {key} 被已运行节点依赖，无法移除")
    nodes = [n for n in nodes if n["node_key"] != key]
    nodes_by_key.pop(key, None)
    edges = [e for e in edges if e.get("source") != key and e.get("target") != key]
    for node in nodes:
        if key in (node.get("depends_on") or []):
            node["depends_on"] = [d for d in node["depends_on"] if d != key]
    return nodes, edges


def _op_edge(
    action: str,
    op: dict[str, Any],
    immutable_keys: set[str],
    edges: list[dict[str, Any]],
    nodes_by_key: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    src, dst = str(op.get("from_node_key") or ""), str(op.get("to_node_key") or "")
    if dst in immutable_keys:
        raise AppError(409, "PLAN_CHANGE_CONFLICT", f"节点 {dst} 已开始执行，不能调整依赖边")
    if action == "add_edge":
        if src not in nodes_by_key or dst not in nodes_by_key:
            raise AppError(422, "PLAN_CHANGE_INVALID", f"依赖边 {src} -> {dst} 引用了不存在的节点")
        deps = list(nodes_by_key[dst].get("depends_on") or [])
        if src not in deps:
            deps.append(src)
            nodes_by_key[dst]["depends_on"] = deps
        edges.append({"source": src, "target": dst, "edge_type": "depends_on"})
        return edges
    if dst in nodes_by_key:
        nodes_by_key[dst]["depends_on"] = [d for d in (nodes_by_key[dst].get("depends_on") or []) if d != src]
    return [e for e in edges if not (e.get("source") == src and e.get("target") == dst)]


def apply_composite_dag_operations(
    db: Session,
    *,
    task: SuperAgentTask,
    revision: SuperAgentPlanRevision,
    proposal: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """应用版本化、类型化的单步或复合 DAG 变更，禁止改动任何已运行/审批中/评审中/已完成节点。"""
    nodes = [dict(item) for item in (revision.nodes_json or [])]
    edges = [dict(item) for item in (revision.edges_json or [])]
    kind = proposal.get("change_kind") or "none"
    if kind == "revise_goal":
        return nodes, edges

    immutable_keys = set(
        db.scalars(
            select(SuperAgentWorkerRun.node_key).where(
                SuperAgentWorkerRun.task_id == task.id,
                SuperAgentWorkerRun.plan_version == task.current_plan_version,
                SuperAgentWorkerRun.phase.in_(tuple(IMMUTABLE_WORKER_PHASES)),
            )
        ).all()
    )
    ops = list(proposal.get("composite_ops") or [])
    if kind != "composite" or not ops:
        ops = [_single_proposal_to_op(proposal)]

    nodes_by_key = {str(n["node_key"]): n for n in nodes}
    for op in ops:
        action = str(op.get("op") or "")
        key = str(op.get("node_key") or "").strip()
        if action in {"update_node", "remove_node"} and key in immutable_keys:
            raise AppError(409, "PLAN_CHANGE_CONFLICT", f"节点 {key} 已进入不可变更状态，禁止改写或移除")
        if action == "add_node":
            _op_add_node(op, nodes, edges, nodes_by_key)
        elif action == "update_node":
            edges = _op_update_node(op, edges, nodes_by_key)
        elif action == "remove_node":
            nodes, edges = _op_remove_node(key, immutable_keys, nodes, edges, nodes_by_key)
        elif action in {"add_edge", "remove_edge"}:
            edges = _op_edge(action, op, immutable_keys, edges, nodes_by_key)
        else:
            raise AppError(422, "PLAN_CHANGE_INVALID", f"不支持的计划变更操作：{action}")
    return nodes, edges


def apply_plan_change(
    db: Session,
    auth: Any,
    project_id: int,
    task: SuperAgentTask,
    proposal: dict[str, Any],
) -> dict[str, Any]:
    """确认后的计划变更：校验版本号、复合操作、依赖拓扑与不可变节点后生成 v+1 计划。"""
    from app.core.deps import require_project_role
    from app.modules.agents.dag_scheduler import launch_dag_scheduler
    from app.modules.agents.event_store import emit_event
    from app.modules.agents.plan_validator import validate_plan_revision
    from app.modules.agents.task_control_service import materialize_plan_workers
    from app.modules.agents.task_orchestrator import _create_plan_revision
    from app.modules.agents.task_planner import generate_structured_plan
    from app.modules.execution.models import Job

    revision = db.scalar(
        select(SuperAgentPlanRevision).where(
            SuperAgentPlanRevision.task_id == task.id,
            SuperAgentPlanRevision.version_no == task.current_plan_version,
        )
    )
    if revision is None:
        raise AppError(409, "PLAN_NOT_FOUND", "当前没有可变更的计划")
    if proposal.get("plan_version") is not None and int(proposal["plan_version"]) != task.current_plan_version:
        raise AppError(409, "PLAN_VERSION_CONFLICT", "计划版本已变化，请刷新后再确认变更")
    nodes, edges = apply_composite_dag_operations(db, task=task, revision=revision, proposal=proposal)
    _, role = require_project_role(db, auth, project_id, min_role="tester")
    if proposal["change_kind"] == "revise_goal" and proposal.get("summary"):
        task.goal = str(proposal["summary"])[:4000]
    plan, _ = generate_structured_plan(
        db, auth, task, goal=task.goal, user_role=role, custom_nodes=nodes, custom_edges=edges,
    )
    existing_workers = list(
        db.scalars(
            select(SuperAgentWorkerRun).where(
                SuperAgentWorkerRun.task_id == task.id,
                SuperAgentWorkerRun.plan_version == task.current_plan_version,
            )
        ).all()
    )
    rev_check = validate_plan_revision(existing_workers, plan)
    if not rev_check["valid"]:
        raise AppError(409, "PLAN_REVISION_INVALID", f"计划变更被拒绝：{'；'.join(rev_check['errors'])}")

    revision.status = "superseded"
    created = _create_plan_revision(
        db, task=task, plan=plan, status="confirmed", created_by_role="human", confirmed_by=auth.user_id,
    )
    materialize_plan_workers(
        db, task=task, plan_rev=created, plan=plan, user_id=auth.user_id, previous_version=revision.version_no,
    )
    task.phase, task.status, task.status_reason = "running", "running", "已确认计划变更"
    task.version += 1
    if task.parent_job_id and (parent_job := db.get(Job, task.parent_job_id)):
        parent_job.phase, parent_job.status = "running", "running"
    emit_event(
        db,
        project_id=project_id,
        task_id=task.id,
        session_id=task.session_id,
        job_id=task.parent_job_id,
        event_family="task.plan.updated",
        payload={"task_id": task.id, "plan_version": created.version_no, "change_kind": proposal["change_kind"]},
    )
    db.commit()
    launch_dag_scheduler(task.id, auth)
    return {
        "action": proposal["change_kind"],
        "worker_id": proposal.get("worker_id"),
        "phase": task.phase,
        "plan_version": created.version_no,
    }
