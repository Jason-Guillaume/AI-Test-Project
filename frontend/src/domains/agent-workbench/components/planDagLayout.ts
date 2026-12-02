/**
 * SuperAgent DAG 计划图布局、15 角色模板元数据与上下游依赖高亮计算纯函数。
 */
import type { Edge, Node } from '@xyflow/react';
import type { PlanRevision, SuperAgentTask, WorkerRun } from '../api/superagentApi';

export interface RoleTemplateOption {
  value: string;
  label: string;
  artifactType: string | null;
}

export const ROLE_TEMPLATE_OPTIONS: RoleTemplateOption[] = [
  { value: 'requirement_analyst', label: '需求分析专家', artifactType: 'requirement' },
  { value: 'test_point_designer', label: '测试点设计专家', artifactType: 'test_point' },
  { value: 'case_designer', label: '测试用例设计专家', artifactType: 'test_case' },
  { value: 'api_analyst', label: '接口契约分析专家', artifactType: 'api_definition' },
  { value: 'api_automator', label: '接口自动化工程师', artifactType: 'api_request' },
  { value: 'web_automator', label: 'Web UI 自动化工程师', artifactType: 'web_step' },
  { value: 'script_engineer', label: '自动化脚本工程师', artifactType: 'script' },
  { value: 'scenario_architect', label: '业务场景编排架构师', artifactType: 'scenario_flow' },
  { value: 'security_analyst', label: '安全测试分析专家', artifactType: 'markdown' },
  { value: 'data_engineer', label: '测试数据工程师', artifactType: 'data_template' },
  { value: 'mock_engineer', label: 'Mock 规则工程师', artifactType: 'mock_rule' },
  { value: 'rag_researcher', label: '知识库检索研究员', artifactType: 'markdown' },
  { value: 'defect_analyst', label: '缺陷根因分析专家', artifactType: 'defect' },
  { value: 'report_summarizer', label: '质量报告汇总专家', artifactType: 'report' },
  { value: 'pipeline_engineer', label: '本地流水线工程师', artifactType: 'pipeline' },
];

export const SUPERVISOR_NODE_ID = '__supervisor__';
export const REVIEWER_NODE_ID = '__reviewer_merge__';
export const HUMAN_GATE_NODE_ID = '__human_gate__';

const PHASE_BORDER_COLORS: Record<string, string> = {
  completed: '#15803d',
  running: '#0284c7',
  failed: '#dc2626',
  timed_out: '#dc2626',
  waiting_input: '#d97706',
  waiting_approval: '#d97706',
  pause_requested: '#d97706',
  paused: '#64748b',
  cancelled: '#94a3b8',
};

function collectReachable(start: string, adjacency: Map<string, string[]>): Set<string> {
  const visited = new Set<string>();
  const queue = [...(adjacency.get(start) ?? [])];
  while (queue.length > 0) {
    const cur = queue.shift()!;
    if (visited.has(cur)) continue;
    visited.add(cur);
    for (const next of adjacency.get(cur) ?? []) {
      if (!visited.has(next)) queue.push(next);
    }
  }
  return visited;
}

export interface DagGraphResult {
  nodes: Node[];
  edges: Edge[];
  upstreamIds: string[];
  downstreamIds: string[];
}

export function buildPlanDagGraph(
  task: SuperAgentTask,
  plan: PlanRevision,
  workers: WorkerRun[],
  selectedId: string | null,
): DagGraphResult {
  const workerMap = new Map<string, WorkerRun>();
  for (const w of workers) {
    if (w.plan_version === plan.version_no || !workerMap.has(w.node_key)) {
      workerMap.set(w.node_key, w);
    }
  }

  const planNodes = plan.nodes_json ?? [];
  const parentsMap = new Map<string, Set<string>>();
  const childrenMap = new Map<string, Set<string>>();
  for (const n of planNodes) {
    parentsMap.set(n.node_key, new Set(n.depends_on ?? []));
    childrenMap.set(n.node_key, new Set());
  }
  for (const edge of plan.edges_json ?? []) {
    parentsMap.get(edge.target)?.add(edge.source);
    childrenMap.get(edge.source)?.add(edge.target);
  }
  for (const n of planNodes) {
    for (const dep of n.depends_on ?? []) {
      childrenMap.get(dep)?.add(n.node_key);
    }
  }

  // 计算每个 Worker 节点拓扑深度
  const depthMap = new Map<string, number>();
  const computeDepth = (key: string, trail = new Set<string>()): number => {
    if (depthMap.has(key)) return depthMap.get(key)!;
    if (trail.has(key)) return 1;
    trail.add(key);
    const deps = Array.from(parentsMap.get(key) ?? []);
    const depth = deps.length ? 1 + Math.max(...deps.map((d) => computeDepth(d, trail))) : 1;
    depthMap.set(key, depth);
    return depth;
  };
  let maxDepth = 1;
  const colRows = new Map<number, string[]>();
  for (const n of planNodes) {
    const d = computeDepth(n.node_key);
    if (d > maxDepth) maxDepth = d;
    colRows.set(d, [...(colRows.get(d) ?? []), n.node_key]);
  }

  // 构建包含 Supervisor、Worker、Reviewer 合并与人工审核节点的完整边集
  const rawEdges: Array<{ id: string; source: string; target: string; animated?: boolean }> = [];
  const outAdj = new Map<string, string[]>();
  const inAdj = new Map<string, string[]>();
  const addEdge = (source: string, target: string, animated = false) => {
    const id = `${source}->${target}`;
    if (rawEdges.some((e) => e.id === id)) return;
    rawEdges.push({ id, source, target, animated });
    outAdj.set(source, [...(outAdj.get(source) ?? []), target]);
    inAdj.set(target, [...(inAdj.get(target) ?? []), source]);
  };

  for (const n of planNodes) {
    const deps = Array.from(parentsMap.get(n.node_key) ?? []);
    const wPhase = workerMap.get(n.node_key)?.phase ?? 'queued';
    if (deps.length === 0) {
      addEdge(SUPERVISOR_NODE_ID, n.node_key, wPhase === 'running');
    } else {
      for (const dep of deps) addEdge(dep, n.node_key, wPhase === 'running');
    }
    if ((childrenMap.get(n.node_key)?.size ?? 0) === 0) {
      addEdge(n.node_key, REVIEWER_NODE_ID, wPhase === 'completed');
    }
  }
  addEdge(REVIEWER_NODE_ID, HUMAN_GATE_NODE_ID, task.phase === 'waiting_approval');

  const upstreamSet = selectedId ? collectReachable(selectedId, inAdj) : new Set<string>();
  const downstreamSet = selectedId ? collectReachable(selectedId, outAdj) : new Set<string>();
  const highlighted = selectedId ? new Set([selectedId, ...upstreamSet, ...downstreamSet]) : null;

  const styleFor = (id: string, borderColor: string, bg: string) => ({
    width: 196,
    borderRadius: 8,
    padding: 8,
    fontSize: 12,
    border: `2px solid ${selectedId === id ? '#0f766e' : borderColor}`,
    background: bg,
    color: 'var(--atp-text)',
    opacity: highlighted && !highlighted.has(id) ? 0.35 : 1,
    boxShadow: selectedId === id ? '0 0 0 3px rgba(15, 118, 110, 0.2)' : undefined,
  });

  const nodes: Node[] = [
    {
      id: SUPERVISOR_NODE_ID,
      position: { x: 20, y: 120 },
      data: { label: `Supervisor 总控\n模式：${task.mode} · 并发 ${task.max_concurrency}` },
      style: styleFor(SUPERVISOR_NODE_ID, '#0f766e', 'var(--atp-brandSoft)'),
    },
    ...planNodes.map((n) => {
      const col = depthMap.get(n.node_key) ?? 1;
      const rows = colRows.get(col) ?? [n.node_key];
      const rowIdx = Math.max(0, rows.indexOf(n.node_key));
      const worker = workerMap.get(n.node_key);
      const phase = worker?.phase ?? (plan.status === 'draft' ? 'draft' : 'queued');
      const roleLabel = ROLE_TEMPLATE_OPTIONS.find((r) => r.value === n.role_template)?.label ?? n.role_template;
      return {
        id: n.node_key,
        position: { x: 20 + col * 245, y: 30 + rowIdx * 118 },
        data: { label: `${n.title}\n${roleLabel} · ${phase}` },
        style: styleFor(n.node_key, PHASE_BORDER_COLORS[phase] ?? 'var(--atp-borderStrong)', 'var(--atp-surface)'),
      };
    }),
    {
      id: REVIEWER_NODE_ID,
      position: { x: 20 + (maxDepth + 1) * 245, y: 120 },
      data: { label: `合并 / Reviewer 复审\n返修 ${task.rework_count}/${task.max_rework_rounds}` },
      style: styleFor(REVIEWER_NODE_ID, '#7c3aed', 'var(--atp-surface)'),
    },
    {
      id: HUMAN_GATE_NODE_ID,
      position: { x: 20 + (maxDepth + 2) * 245, y: 120 },
      data: { label: '人工终审与幂等入库\n审核确认后写入正式业务库' },
      style: styleFor(HUMAN_GATE_NODE_ID, '#d97706', 'var(--atp-surface)'),
    },
  ];

  const edges: Edge[] = rawEdges.map((e) => {
    const related = !highlighted || (highlighted.has(e.source) && highlighted.has(e.target));
    return {
      id: e.id,
      source: e.source,
      target: e.target,
      animated: e.animated || (Boolean(selectedId) && related),
      style: {
        stroke: selectedId && related ? '#0f766e' : 'var(--atp-muted)',
        strokeWidth: selectedId && related ? 2.4 : 1.4,
        opacity: related ? 1 : 0.25,
      },
    };
  });

  return {
    nodes,
    edges,
    upstreamIds: Array.from(upstreamSet),
    downstreamIds: Array.from(downstreamSet),
  };
}
