"""SuperAgent 结构化 DAG 计划契约与确定性校验器（PlanValidator）。

强制安全与结构门禁：
- Kahn 拓扑排序环路检测（任何环路直接拒绝）；
- 节点 key 唯一性、边与前置依赖存在性、节点总数上限（<= max_nodes）；
- 15 个单层角色模板白名单（禁止递归派生子 Worker）；
- 工具权限最小交集校验（viewer 严禁写/执行工具）；
- 拒绝将可执行代码作为计划指令（检测 exec/eval/subprocess/os.system/#!/__import__）；
- 修订计划不可原地篡改已开始或已完成节点，并精确计算受影响的下游未开始节点。
"""
from __future__ import annotations

import json
import re
from collections import deque
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.core.deps import PROJECT_ROLE_RANK
from app.modules.agents.tool_registry import PLATFORM_TOOLS

# 禁止混入计划文本/输入中的可执行代码特征
FORBIDDEN_CODE_PATTERN = re.compile(
    r"(\bexec\s*\(|\beval\s*\(|\bsubprocess\b|\bos\.system\b|#!/|\b__import__\s*\()",
    re.IGNORECASE,
)

# 单层约束：严禁 Worker 声明派生子 Worker 或改写计划的工具
FORBIDDEN_RECURSIVE_TOOLS: frozenset[str] = frozenset(
    {"spawn_worker", "create_worker", "create_subtask", "revise_plan", "delegate_sub_agent"}
)

IMMUTABLE_WORKER_PHASES: frozenset[str] = frozenset(
    {"running", "completed", "failed", "waiting_input", "waiting_approval", "pause_requested", "paused", "cancelled"}
)

MAX_PARTITION_DAG_NODES = 128


@dataclass(frozen=True)
class RoleTemplateSpec:
    """单层 Worker 角色模板元信息。"""

    key: str
    label: str
    default_artifact_type: str | None
    routing_tag: str
    default_tools: tuple[str, ...]


# 预置 15 个单层角色模板白名单（绝不允许递归派生）
ROLE_TEMPLATES: dict[str, RoleTemplateSpec] = {
    t.key: t
    for t in [
        RoleTemplateSpec("requirement_analyst", "需求分析专家", "requirement", "reasoning", ("query_project", "query_apis", "search_knowledge", "load_skill_content")),
        RoleTemplateSpec("test_point_designer", "测试点设计专家", "test_point", "reasoning", ("query_project", "query_apis", "get_api_definition", "generate_test_points", "search_knowledge", "load_skill_content")),
        RoleTemplateSpec("case_designer", "测试用例设计专家", "test_case", "reasoning", ("query_project", "query_apis", "get_api_definition", "query_test_cases", "generate_test_points", "search_knowledge", "load_skill_content")),
        RoleTemplateSpec("api_analyst", "接口契约分析专家", "api_definition", "reasoning", ("query_project", "query_apis", "get_api_definition", "search_knowledge", "load_skill_content")),
        RoleTemplateSpec("api_automator", "接口自动化工程师", "api_request", "coding", ("query_project", "query_apis", "get_api_definition", "debug_api", "execute_test_suite", "get_run_results", "search_knowledge", "load_skill_content")),
        RoleTemplateSpec("web_automator", "Web UI 自动化工程师", "web_step", "coding", ("query_project", "query_test_cases", "get_run_results", "query_reports", "search_knowledge", "load_skill_content")),
        RoleTemplateSpec("script_engineer", "自动化脚本工程师", "script", "coding", ("query_project", "query_apis", "get_api_definition", "query_test_cases", "inspect_workspace", "analyze_project_build", "search_knowledge", "load_skill_content")),
        RoleTemplateSpec("scenario_architect", "业务场景编排架构师", "scenario_flow", "reasoning", ("query_project", "query_apis", "get_api_definition", "get_run_results", "search_knowledge", "load_skill_content")),
        RoleTemplateSpec("security_analyst", "安全测试分析专家", "markdown", "reasoning", ("query_project", "query_apis", "get_api_definition", "search_knowledge", "load_skill_content")),
        RoleTemplateSpec("data_engineer", "测试数据工程师", "data_template", "coding", ("query_project", "query_apis", "get_api_definition", "generate_test_data", "search_knowledge", "load_skill_content")),
        RoleTemplateSpec("mock_engineer", "Mock 规则工程师", "mock_rule", "coding", ("query_project", "query_apis", "get_api_definition", "search_knowledge", "load_skill_content")),
        RoleTemplateSpec("rag_researcher", "知识库检索研究员", "markdown", "fast_chat", ("search_knowledge", "query_project")),
        RoleTemplateSpec("defect_analyst", "缺陷根因分析专家", "defect", "reasoning", ("query_project", "get_run_results", "query_reports", "list_jobs", "read_pipeline_logs", "search_knowledge", "load_skill_content")),
        RoleTemplateSpec("report_summarizer", "质量报告汇总专家", "report", "fast_chat", ("query_project", "get_run_results", "query_reports", "list_jobs")),
        RoleTemplateSpec("pipeline_engineer", "本地流水线工程师", "pipeline", "coding", ("query_project", "inspect_workspace", "analyze_project_build", "validate_local_pipeline", "read_pipeline_logs", "query_pipeline_artifacts", "list_jobs")),
    ]
}


class PlanNodeSpec(BaseModel):
    """结构化 DAG 计划节点定义。"""

    node_key: str = Field(..., min_length=1, max_length=80)
    title: str = Field(..., min_length=1, max_length=200)
    node_type: Literal["worker", "review"] = "worker"
    role_template: str = Field(..., min_length=1, max_length=64)
    depends_on: list[str] = Field(default_factory=list)
    inputs: dict[str, Any] = Field(default_factory=dict)
    output_schema: str = Field(default="", max_length=80)
    tool_scope: list[str] = Field(default_factory=list)
    tool_scope_explicit: bool = False
    skill_slugs: list[str] = Field(default_factory=list)
    mcp_ids: list[int] = Field(default_factory=list)
    token_budget: int = Field(default=16000, ge=512, le=500000)
    timeout_seconds: int = Field(default=300, ge=5, le=3600)
    max_retries: int = Field(default=2, ge=0, le=5)
    is_idempotent: bool = True
    requires_confirmation: bool = False
    produces_artifact_type: str | None = None
    partition_id: str | None = None
    is_partition_merge: bool = False


class PlanEdgeSpec(BaseModel):
    """结构化 DAG 计划有向边定义。"""

    source: str = Field(..., min_length=1, max_length=80)
    target: str = Field(..., min_length=1, max_length=80)


class PlanBudgetSpec(BaseModel):
    """计划预算与并发上限。"""

    max_concurrency: int = Field(default=3, ge=1, le=16)
    token_budget: int = Field(default=120000, ge=1024, le=2000000)
    cost_budget_usd: float = Field(default=5.0, ge=0.0, le=1000.0)
    max_rework_rounds: int = Field(default=2, ge=0, le=5)


class StructuredTaskPlan(BaseModel):
    """SuperAgent 版本化结构化任务执行计划契约。"""

    goal: str = Field(..., min_length=1, max_length=4000)
    nodes: list[PlanNodeSpec] = Field(default_factory=list)
    edges: list[PlanEdgeSpec] = Field(default_factory=list)
    confirmation_points: list[str] = Field(default_factory=list)
    budget: PlanBudgetSpec = Field(default_factory=PlanBudgetSpec)


def _check_code_injection(plan: StructuredTaskPlan) -> list[str]:
    errors: list[str] = []
    if FORBIDDEN_CODE_PATTERN.search(plan.goal):
        errors.append("计划目标包含禁止的可执行代码片段，拒绝将可执行代码作为计划")
    for node in plan.nodes:
        serialized = f"{node.title} {json.dumps(node.inputs, ensure_ascii=False)}"
        if FORBIDDEN_CODE_PATTERN.search(serialized):
            errors.append(f"节点 {node.node_key} 包含禁止的可执行代码片段（exec/eval/subprocess/os.system/#!/__import__）")
    return errors


def _build_dependency_graph(plan: StructuredTaskPlan, node_keys: set[str]) -> tuple[dict[str, set[str]], list[str]]:
    errors: list[str] = []
    deps: dict[str, set[str]] = {k: set() for k in node_keys}
    for node in plan.nodes:
        for dep in node.depends_on:
            if dep == node.node_key:
                errors.append(f"节点 {node.node_key} 禁止依赖自身")
            elif dep not in node_keys:
                errors.append(f"节点 {node.node_key} 的前置依赖 {dep} 不存在")
            else:
                deps[node.node_key].add(dep)
    for edge in plan.edges:
        if edge.source not in node_keys:
            errors.append(f"边起点 {edge.source} 不存在")
        elif edge.target not in node_keys:
            errors.append(f"边终点 {edge.target} 不存在")
        elif edge.source == edge.target:
            errors.append(f"边 {edge.source} -> {edge.target} 构成自环")
        else:
            deps[edge.target].add(edge.source)
    return deps, errors


def _kahn_cycle_check(deps: dict[str, set[str]]) -> bool:
    """使用 Kahn 拓扑排序检测有向图是否存在环路，存在环路返回 True。"""
    in_degree = {k: len(v) for k, v in deps.items()}
    children: dict[str, list[str]] = {k: [] for k in deps}
    for target, parents in deps.items():
        for parent in parents:
            children[parent].append(target)
    queue = deque(k for k, deg in in_degree.items() if deg == 0)
    visited = 0
    while queue:
        cur = queue.popleft()
        visited += 1
        for nxt in children[cur]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)
    return visited != len(deps)


def _validate_node_permissions(
    node: PlanNodeSpec, *, user_role: str, allowed_tools: set[str] | None
) -> list[str]:
    errors: list[str] = []
    if node.role_template not in ROLE_TEMPLATES:
        errors.append(f"节点 {node.node_key} 使用了未授权的角色模板：{node.role_template}")
        return errors
    user_rank = PROJECT_ROLE_RANK.get(user_role, 0)
    for tool_name in node.tool_scope:
        if tool_name in FORBIDDEN_RECURSIVE_TOOLS:
            errors.append(f"节点 {node.node_key} 违反单层约束，禁止声明递归派生工具：{tool_name}")
            continue
        if allowed_tools is not None and tool_name not in allowed_tools:
            errors.append(f"节点 {node.node_key} 工具 {tool_name} 超出允许工具集合")
            continue
        spec = PLATFORM_TOOLS.get(tool_name)
        if spec is None:
            if not tool_name.startswith("mcp_"):
                errors.append(f"节点 {node.node_key} 声明了不存在的工具：{tool_name}")
            continue
        if user_role == "viewer" and (spec.has_side_effects or spec.permission != "viewer"):
            errors.append(f"只读角色 viewer 禁止在节点 {node.node_key} 中使用写/执行工具：{tool_name}")
        elif user_rank < PROJECT_ROLE_RANK.get(spec.permission, 99):
            errors.append(f"当前角色 ({user_role}) 无权在节点 {node.node_key} 中调用工具：{tool_name}")
    return errors


def validate_task_plan(
    plan: StructuredTaskPlan | dict[str, Any],
    *,
    user_role: str,
    max_nodes: int = 12,
    allowed_tools: list[str] | set[str] | None = None,
    allow_partition_expansion: bool = True,
) -> list[str]:
    """执行完整结构化计划门禁校验，返回中文错误列表（空列表表示通过）。"""
    parsed = plan if isinstance(plan, StructuredTaskPlan) else StructuredTaskPlan.model_validate(plan)
    errors: list[str] = []
    if not parsed.nodes:
        return ["执行计划至少需要包含 1 个有效节点"]
    has_partitions = any(node.partition_id for node in parsed.nodes)
    effective_max_nodes = max(max_nodes, MAX_PARTITION_DAG_NODES) if (has_partitions and allow_partition_expansion) else max_nodes
    if len(parsed.nodes) > effective_max_nodes:
        errors.append(f"执行计划节点数（{len(parsed.nodes)}）超出团队上限（{effective_max_nodes}）")

    seen_keys: set[str] = set()
    seen_partitions: set[str] = set()
    for node in parsed.nodes:
        if node.node_key in seen_keys:
            errors.append(f"节点 key 重复：{node.node_key}")
        seen_keys.add(node.node_key)
        if node.partition_id:
            if node.partition_id in seen_partitions:
                errors.append(f"分片 ID 重复：{node.partition_id}")
            seen_partitions.add(node.partition_id)

    deps, graph_errors = _build_dependency_graph(parsed, seen_keys)
    errors.extend(graph_errors)
    if not graph_errors and _kahn_cycle_check(deps):
        errors.append("执行计划 DAG 检测到依赖环路（Kahn 拓扑排序未通过），必须为无环图")

    allowed_set = set(allowed_tools) if allowed_tools is not None else None
    for node in parsed.nodes:
        errors.extend(_validate_node_permissions(node, user_role=user_role, allowed_tools=allowed_set))
    errors.extend(_check_code_injection(parsed))
    return errors


def validate_plan_revision(
    existing_workers: list[Any],
    new_plan: StructuredTaskPlan | dict[str, Any],
) -> dict[str, Any]:
    """校验计划修订合法性：已开始/已完成节点不可原地篡改，并计算受影响下游未开始节点。"""
    parsed = new_plan if isinstance(new_plan, StructuredTaskPlan) else StructuredTaskPlan.model_validate(new_plan)
    new_nodes_map = {n.node_key: n for n in parsed.nodes}
    existing_map = {w.node_key: w for w in existing_workers}

    errors: list[str] = []
    preserved_nodes: list[str] = []
    changed_keys: set[str] = set()

    for key, worker in existing_map.items():
        is_immutable = worker.phase in IMMUTABLE_WORKER_PHASES or worker.status not in {"queued"}
        new_node = new_nodes_map.get(key)
        if is_immutable:
            if new_node is None:
                errors.append(f"节点 {key} 已进入 {worker.phase} 状态，禁止从修订计划中删除")
                continue
            if new_node.role_template != worker.role_template or sorted(new_node.depends_on) != sorted(worker.depends_on_keys or []):
                errors.append(f"节点 {key} 已进入 {worker.phase} 状态，禁止原地篡改其角色或前置依赖")
                continue
            preserved_nodes.append(key)
        else:
            if new_node is None or new_node.role_template != worker.role_template or new_node.inputs != (worker.input_json or {}) or sorted(new_node.depends_on) != sorted(worker.depends_on_keys or []):
                changed_keys.add(key)

    added_nodes = [k for k in new_nodes_map if k not in existing_map]
    removed_unstarted = [k for k in existing_map if k not in new_nodes_map and k not in preserved_nodes]
    changed_keys.update(added_nodes)

    children: dict[str, list[str]] = {n.node_key: [] for n in parsed.nodes}
    for n in parsed.nodes:
        for dep in n.depends_on:
            if dep in children:
                children[dep].append(n.node_key)
    for e in parsed.edges:
        if e.source in children and e.target not in children[e.source]:
            children[e.source].append(e.target)

    affected: set[str] = set()
    queue = deque(changed_keys)
    while queue:
        cur = queue.popleft()
        for child in children.get(cur, []):
            if child not in affected and child not in preserved_nodes:
                affected.add(child)
                queue.append(child)

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "preserved_nodes": sorted(preserved_nodes),
        "added_nodes": sorted(added_nodes),
        "removed_unstarted_nodes": sorted(removed_unstarted),
        "affected_downstream_nodes": sorted(affected),
    }
