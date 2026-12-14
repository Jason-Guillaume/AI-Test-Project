"""确定性资源范围分片器与分片 DAG 计划构建器（兼容重导出账本与重试门面）。

核心不变量：
- 对同一 SelectionManifest 永远按 (resource_type, folder_id, id) 与 Token/条目预算生成确定性分片；
- 为每个分片映射单层白名单 Worker 节点并附带确定性汇总合并节点，复用既有 Planner/DAG/Worker 编排与审查门禁；
- 分片数量超限直接显式 422 拒绝，绝不静默丢弃任意分片或资产。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from app.core.errors import AppError
from app.modules.agents.context_manifest import canonical_sort_key, estimate_item_detail_tokens
from app.modules.agents.context_partition_ledger import (
    MERGE_NODE_KEY,
    VALID_ASSET_STATUSES,
    init_partition_state,
    mark_partition_outcome,
    mark_partition_running,
    merge_partition_outputs,
    reconcile_partition_versions,
    retry_failed_partitions,
)
from app.modules.agents.plan_validator import (
    ROLE_TEMPLATES,
    PlanBudgetSpec,
    PlanEdgeSpec,
    PlanNodeSpec,
    StructuredTaskPlan,
)

DEFAULT_PARTITION_TOKEN_BUDGET = 12000
DEFAULT_MAX_ITEMS_PER_PARTITION = 60
MAX_PARTITION_BATCH_NODES = 120

_ROLE_BY_RESOURCE_TYPE: dict[str, str] = {
    "api_definition": "api_analyst",
    "test_case": "case_designer",
    "requirement": "requirement_analyst",
    "test_point": "test_point_designer",
    "scenario": "scenario_architect",
    "script": "script_engineer",
    "defect": "defect_analyst",
    "report": "report_summarizer",
    "pipeline": "pipeline_engineer",
    "knowledge_document": "rag_researcher",
    "knowledge_section": "rag_researcher",
    "knowledge_base": "rag_researcher",
}

__all__ = [
    "DEFAULT_MAX_ITEMS_PER_PARTITION",
    "DEFAULT_PARTITION_TOKEN_BUDGET",
    "MAX_PARTITION_BATCH_NODES",
    "MERGE_NODE_KEY",
    "VALID_ASSET_STATUSES",
    "build_deterministic_partitions",
    "build_partitioned_plan",
    "init_partition_state",
    "mark_partition_outcome",
    "mark_partition_running",
    "merge_partition_outputs",
    "reconcile_partition_versions",
    "retry_failed_partitions",
]


def _partition_digest(project_id: int, resource_type: str, folder_id: int | None, refs: list[dict[str, Any]]) -> str:
    canonical = [
        project_id,
        resource_type,
        folder_id,
        [(r["resource_type"], r["id"], str(r.get("version") or "")) for r in refs],
    ]
    raw = json.dumps(canonical, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12]


def _make_partition_record(
    project_id: int, index: int, resource_type: str, folder_id: int | None,
    entries: list[dict[str, Any]], est_tokens: int,
) -> dict[str, Any]:
    refs = [
        {
            "resource_type": e["resource_type"],
            "id": int(e["id"]),
            "version": e.get("version"),
            "title": str(e.get("title") or "")[:120],
            "folder_id": e.get("folder_id"),
        }
        for e in entries
    ]
    digest = _partition_digest(project_id, resource_type, folder_id, refs)
    return {
        "partition_id": f"batch_{index:03d}_{digest}",
        "index": index,
        "resource_type": resource_type,
        "folder_id": folder_id,
        "worker_node_key": f"scope_batch_{index:03d}",
        "item_count": len(refs),
        "estimated_tokens": est_tokens,
        "item_refs": refs,
        "status": "pending",
        "artifact_id": None,
        "attempt_no": 0,
        "error_reason": "",
    }


def build_deterministic_partitions(
    manifest: dict[str, Any],
    *,
    token_budget_per_partition: int = DEFAULT_PARTITION_TOKEN_BUDGET,
    max_items_per_partition: int = DEFAULT_MAX_ITEMS_PER_PARTITION,
    max_partitions: int = MAX_PARTITION_BATCH_NODES,
) -> list[dict[str, Any]]:
    """按 (resource_type, folder_id) 与双有界预算（Token + 条目数）将 Manifest 确定性切分为批次。"""
    entries = list(manifest.get("entries") or [])
    if not entries:
        return []
    project_id = int(manifest.get("project_id") or 0)
    tok_budget = max(512, int(token_budget_per_partition))
    item_cap = max(1, int(max_items_per_partition))

    ordered = sorted(entries, key=canonical_sort_key)
    grouped: list[tuple[str, int | None, list[dict[str, Any]]]] = []
    for entry in ordered:
        rt = str(entry.get("resource_type") or "")
        fid = entry.get("folder_id") if isinstance(entry.get("folder_id"), int) else None
        if not grouped or grouped[-1][0] != rt or grouped[-1][1] != fid:
            grouped.append((rt, fid, [entry]))
        else:
            grouped[-1][2].append(entry)

    partitions: list[dict[str, Any]] = []
    for rt, fid, bucket in grouped:
        cur_items: list[dict[str, Any]] = []
        cur_tokens = 0
        for entry in bucket:
            raw_est = entry.get("estimated_budget")
            etok = int(raw_est) if isinstance(raw_est, int) else estimate_item_detail_tokens(entry)
            if cur_items and (len(cur_items) >= item_cap or cur_tokens + etok > tok_budget):
                partitions.append(_make_partition_record(project_id, len(partitions), rt, fid, cur_items, cur_tokens))
                cur_items = []
                cur_tokens = 0
            cur_items.append(entry)
            cur_tokens += etok
        if cur_items:
            partitions.append(_make_partition_record(project_id, len(partitions), rt, fid, cur_items, cur_tokens))

    if len(partitions) > max_partitions:
        raise AppError(
            422,
            "PARTITION_COUNT_LIMIT_EXCEEDED",
            f"当前选择拆分出 {len(partitions)} 个分片，超出单次任务分片上限（{max_partitions}）；请缩小范围或调大分片预算。",
            details={"partition_count": len(partitions), "max_partitions": max_partitions},
        )
    return partitions


def build_partitioned_plan(
    manifest: dict[str, Any],
    *,
    goal: str,
    budget: PlanBudgetSpec,
    role_override: str | None = None,
    token_budget_per_partition: int = DEFAULT_PARTITION_TOKEN_BUDGET,
    max_items_per_partition: int = DEFAULT_MAX_ITEMS_PER_PARTITION,
    include_merge_node: bool = True,
) -> tuple[StructuredTaskPlan, dict[str, Any]]:
    """根据完整 Manifest 构建确定性分片执行 DAG 计划与初始化账本。"""
    partitions = build_deterministic_partitions(
        manifest,
        token_budget_per_partition=token_budget_per_partition,
        max_items_per_partition=max_items_per_partition,
    )
    state = init_partition_state(manifest, partitions)
    nodes: list[PlanNodeSpec] = []
    edges: list[PlanEdgeSpec] = []
    batch_keys: list[str] = []

    for part in partitions:
        role = role_override if (role_override and role_override in ROLE_TEMPLATES) else _ROLE_BY_RESOURCE_TYPE.get(part["resource_type"], "api_analyst")
        spec = ROLE_TEMPLATES[role]
        node_key = part["worker_node_key"]
        batch_keys.append(node_key)
        folder_hint = f"目录#{part['folder_id']}" if part["folder_id"] is not None else "根级/跨目录"
        nodes.append(
            PlanNodeSpec(
                node_key=node_key,
                title=f"分片 #{part['index'] + 1} ({part['resource_type']} / {folder_hint}, {part['item_count']} 项)",
                role_template=role,
                depends_on=[],
                inputs={
                    "instruction": f"完整处理分片 {part['partition_id']} 内的全部 {part['item_count']} 项授权资产，绝不抽样遗漏。目标：{goal[:200]}",
                    "partition_id": part["partition_id"],
                    "partition_index": part["index"],
                    "partition_refs": part["item_refs"],
                    "manifest_digest": manifest.get("selection_digest") or "",
                },
                tool_scope=list(spec.default_tools),
                token_budget=min(max(part["estimated_tokens"] + 2048, 4096), budget.token_budget),
                produces_artifact_type=spec.default_artifact_type,
                partition_id=part["partition_id"],
            )
        )

    if include_merge_node and batch_keys:
        merge_spec = ROLE_TEMPLATES["report_summarizer"]
        nodes.append(
            PlanNodeSpec(
                node_key=MERGE_NODE_KEY,
                title=f"汇总合并全部 {len(batch_keys)} 个分片结果（共 {state['total_assets']} 项资产）",
                role_template="report_summarizer",
                depends_on=list(batch_keys),
                inputs={
                    "instruction": f"按确定性顺序合并全部分片产出并校验覆盖率。目标：{goal[:200]}",
                    "is_partition_merge": True,
                    "manifest_digest": manifest.get("selection_digest") or "",
                },
                tool_scope=list(merge_spec.default_tools),
                produces_artifact_type="markdown",
                is_partition_merge=True,
            )
        )
        edges.extend(PlanEdgeSpec(source=k, target=MERGE_NODE_KEY) for k in batch_keys)

    return StructuredTaskPlan(goal=goal, nodes=nodes, edges=edges, budget=budget), state
