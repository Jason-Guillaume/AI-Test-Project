"""Supervisor 快速响应、复杂度评估与结构化 DAG 任务计划生成器。

职责边界：
- 根据任务目标、页面上下文与团队策略生成多分支并发 DAG（并强制经过 PlanValidator 校验）；
- 为 direct 模式提供快速 Supervisor 响应（不创建 Worker 子作业）；
- 为运行中的多 Worker 任务提供非阻塞的 Supervisor 进度问答与上下文补充回复。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.core.errors import AppError
from app.modules.agents.context_manager import estimate_tokens_marked
from app.modules.agents.models import AgentMessage
from app.modules.agents.plan_validator import (
    ROLE_TEMPLATES,
    PlanBudgetSpec,
    PlanEdgeSpec,
    PlanNodeSpec,
    StructuredTaskPlan,
    validate_task_plan,
)
from app.modules.agents.tool_registry import PLATFORM_TOOLS
from app.modules.agents.workspace_models import (
    SuperAgentArtifact,
    SuperAgentHumanRequest,
    SuperAgentTask,
    SuperAgentWorkerRun,
)
from app.modules.knowledge.schemas import KnowledgeSearchRequest
from app.modules.knowledge.service import KnowledgeService


def _safe_tools_for_role(role_template: str, user_role: str) -> list[str]:
    tpl = ROLE_TEMPLATES[role_template]
    tools: list[str] = []
    for name in tpl.default_tools:
        spec = PLATFORM_TOOLS.get(name)
        if spec is None:
            continue
        if user_role == "viewer" and (spec.has_side_effects or spec.permission != "viewer"):
            continue
        tools.append(name)
    return tools


def _make_node(
    key: str, title: str, role: str, user_role: str, *, inputs: dict[str, Any], depends_on: list[str] | None = None, artifact: str | None = None
) -> PlanNodeSpec:
    return PlanNodeSpec(
        node_key=key, title=title, role_template=role, depends_on=depends_on or [],
        inputs=inputs, tool_scope=_safe_tools_for_role(role, user_role), produces_artifact_type=artifact,
    )


def _build_default_nodes(goal: str, page_context: dict[str, Any], user_role: str) -> tuple[list[PlanNodeSpec], list[PlanEdgeSpec]]:
    lower = goal.lower()
    rtype = str(page_context.get("resource_type") or "")
    base_in: dict[str, Any] = {"resource_type": rtype, "resource_ids": list(page_context.get("resolved_ids") or [])}
    if "require_missing_rule" in goal:
        base_in["require_missing_rule"] = True
    kb_in = {"query": goal[:200], "skip_artifact": True}

    if rtype == "script" or "脚本" in goal or "pytest" in lower:
        nodes = [
            _make_node("api_analysis", "接口与代码上下文分析", "api_analyst", user_role, inputs={**base_in, "skip_artifact": True}),
            _make_node("kb_research", "项目规范与知识库检索", "rag_researcher", user_role, inputs=kb_in),
            _make_node("script_synthesis", "生成自动化脚本草稿", "script_engineer", user_role, inputs={**base_in, "produces_artifact_type": "script"}, depends_on=["api_analysis", "kb_research"], artifact="script"),
        ]
        return nodes, [PlanEdgeSpec(source="api_analysis", target="script_synthesis"), PlanEdgeSpec(source="kb_research", target="script_synthesis")]

    if rtype == "defect" or "缺陷" in goal or "根因" in goal:
        return [
            _make_node("kb_research", "历史故障与规范检索", "rag_researcher", user_role, inputs=kb_in),
            _make_node("defect_triage", "失败根因定位与缺陷草稿生成", "defect_analyst", user_role, inputs={**base_in, "produces_artifact_type": "defect"}, artifact="defect"),
        ], []

    if rtype == "scenario" or "场景" in goal:
        nodes = [
            _make_node("api_analysis", "关联接口契约分析", "api_analyst", user_role, inputs={**base_in, "skip_artifact": True}),
            _make_node("kb_research", "业务流程规则检索", "rag_researcher", user_role, inputs=kb_in),
            _make_node("scenario_design", "业务场景编排草稿生成", "scenario_architect", user_role, inputs={**base_in, "produces_artifact_type": "scenario_flow"}, depends_on=["api_analysis", "kb_research"], artifact="scenario_flow"),
        ]
        return nodes, [PlanEdgeSpec(source="api_analysis", target="scenario_design"), PlanEdgeSpec(source="kb_research", target="scenario_design")]

    if rtype == "pipeline" or "流水线" in goal or "pipeline" in lower:
        return [_make_node("pipeline_design", "本地受控流水线配置生成", "pipeline_engineer", user_role, inputs={**base_in, "produces_artifact_type": "pipeline"}, artifact="pipeline")], []

    nodes = [
        _make_node("api_analysis", "接口契约与历史用例分析", "api_analyst", user_role, inputs={**base_in, "skip_artifact": True}),
        _make_node("kb_research", "项目知识库业务规则检索", "rag_researcher", user_role, inputs=kb_in),
        _make_node("case_synthesis", "结构化测试用例草稿生成", "case_designer", user_role, inputs={**base_in, "produces_artifact_type": "test_case"}, depends_on=["api_analysis", "kb_research"], artifact="test_case"),
    ]
    return nodes, [PlanEdgeSpec(source="api_analysis", target="case_synthesis"), PlanEdgeSpec(source="kb_research", target="case_synthesis")]


def generate_structured_plan(
    *,
    goal: str,
    page_context: dict[str, Any],
    team_snapshot: dict[str, Any],
    user_role: str,
    custom_nodes: list[dict[str, Any]] | None = None,
    custom_edges: list[dict[str, Any]] | None = None,
) -> StructuredTaskPlan:
    """生成并通过 PlanValidator 校验结构化执行计划，不通过则抛出 422 PLAN_VALIDATION_FAILED。"""
    max_nodes = int(team_snapshot.get("max_nodes") or 12)
    budget = PlanBudgetSpec(
        max_concurrency=int(team_snapshot.get("max_concurrency") or 3),
        token_budget=int(team_snapshot.get("token_budget") or 120000),
        cost_budget_usd=float(team_snapshot.get("cost_budget_usd") or 5.0),
        max_rework_rounds=int(team_snapshot.get("max_rework_rounds") or 2),
    )
    if custom_nodes is not None:
        nodes = [PlanNodeSpec.model_validate(n) for n in custom_nodes]
        edges = [PlanEdgeSpec.model_validate(e) for e in (custom_edges or [])]
        for node in nodes:
            for dep in node.depends_on:
                if not any(e.source == dep and e.target == node.node_key for e in edges):
                    edges.append(PlanEdgeSpec(source=dep, target=node.node_key))
    else:
        nodes, edges = _build_default_nodes(goal, page_context, user_role)

    plan = StructuredTaskPlan(
        goal=goal,
        nodes=nodes,
        edges=edges,
        confirmation_points=["artifact_review"],
        budget=budget,
    )
    errors = validate_task_plan(plan, user_role=user_role, max_nodes=max_nodes)
    if errors:
        raise AppError(422, "PLAN_VALIDATION_FAILED", f"计划校验未通过：{'；'.join(errors)}")
    return plan


def run_supervisor_direct_reply(
    db: Session,
    auth: AuthContext,
    task: SuperAgentTask,
    page_context: dict[str, Any],
    message: str,
) -> dict[str, Any]:
    """Supervisor 直聊模式快速响应（绝不创建 Worker 子作业，但支持只读知识库与上下文检索）。"""
    hits_summary: list[str] = []
    citations: list[dict[str, Any]] = []
    try:
        kb_res = KnowledgeService.agent_search(db, auth, task.project_id, KnowledgeSearchRequest(query=message[:300], top_k=3))
        for h in kb_res.hits:
            hits_summary.append(f"《{h.title}》(score={h.score:.2f}): {h.content[:140]}")
            citations.append({"document_id": h.document_id, "chunk_id": h.chunk_id, "title": h.title, "score": h.score, "untrusted_data": True})
    except Exception:  # noqa: BLE001
        pass

    ctx_count = len(page_context.get("resolved_resources") or [])
    lines = [f"【Supervisor 直聊响应】已收到你的问题：{message[:200]}"]
    if ctx_count:
        lines.append(f"- 已核验当前页面上下文资源 {ctx_count} 项（角色：{page_context.get('effective_role')}）。")
    if hits_summary:
        lines.append("- 命中项目知识库参考（不可信外部参考数据）：\n  " + "\n  ".join(hits_summary))
    else:
        lines.append("- 当前为轻量直聊问答模式，未派生后台 Worker 子任务；如需多角色协作产出草稿，请切换至 execute 或 plan_first 模式。")
    reply_text = "\n".join(lines)

    user_msg = AgentMessage(
        session_id=task.session_id, role="user", content=message,
        message_parts_json=[{"kind": "user_prompt", "content": message}],
        token_count=estimate_tokens_marked(message), usage_source="estimated",
    )
    assistant_msg = AgentMessage(
        session_id=task.session_id, role="assistant", content=reply_text,
        message_parts_json=[{"kind": "text", "content": reply_text}],
        structured_output={"mode": "direct", "citations": citations},
        token_count=estimate_tokens_marked(reply_text), usage_source="estimated",
    )
    db.add(user_msg)
    db.add(assistant_msg)
    db.flush()
    return {"message_id": assistant_msg.id, "reply": reply_text, "citations": citations}


def build_supervisor_status_reply(
    task: SuperAgentTask,
    workers: list[SuperAgentWorkerRun],
    pending_reqs: list[SuperAgentHumanRequest],
    artifacts: list[SuperAgentArtifact],
    message: str,
) -> str:
    """在后台 Worker 运行期间非阻塞响应用户追问，诚实汇报当前真实状态。"""
    completed = sum(1 for w in workers if w.phase == "completed")
    running = [w.node_key for w in workers if w.phase == "running"]
    waiting = [w.node_key for w in workers if w.phase in {"waiting_input", "waiting_approval", "paused"}]
    failed = [w.node_key for w in workers if w.phase == "failed"]

    parts = [
        f"【Supervisor 实时协调回复】已记录你的补充消息：「{message[:140]}」",
        f"- 任务当前阶段：{task.phase}（计划版本 v{task.current_plan_version}，已完成 {completed}/{len(workers)} 个 Worker）。",
    ]
    if running:
        parts.append(f"- 正在并发运行节点：{', '.join(running)}")
    if waiting:
        parts.append(f"- 待处理/暂停节点：{', '.join(waiting)}（待办 Inbox 共 {len(pending_reqs)} 项）")
    if failed:
        parts.append(f"- 失败节点：{', '.join(failed)}（可单独重试失败 Worker，已完成分支产物已保留）")
    if artifacts:
        parts.append(f"- 已生成草稿产物：{len(artifacts)} 份（可随时进入审核或乐观锁编辑）")
    return "\n".join(parts)
